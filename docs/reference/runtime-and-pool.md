# Runtime & Pool

The `pgdorm` runtime executes compiled queries over a Tokio PostgreSQL v3 binary wire pool with 1-RTT pipelining, prepared statement caching, zero-copy Arrow streaming, and structured diagnostics.

See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md), [Pipelining, Prepared & Streaming](../story/10_pipelining_prepared_stream.md), [Arrow & Polars Analytics](../story/16_arrow_polars_analytics.md), and [Web API & Telemetry](../story/18_web_api_and_telemetry.md).

---

## Pools & Connections

### `Pool` {#Pool}

```python title="signature"
class Pool:
    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        max_size: int = 8,
        search_path: str | Sequence[str] | None = None,
        pool_mode: PoolMode = "direct",
        prepared_statements: bool = True,
        prepare_threshold: int = 1,
        acquire_timeout: float | None = 30.0,
        max_waiting: int | None = None,
        max_queries: int | None = None,
        max_lifetime: float | None = None,
        idle_timeout: float | None = None,
        test_before_acquire: bool = False,
        application_name: str | None = None,
        after_connect: Callable[[Connection], Awaitable[None]] | None = None,
        telemetry: TelemetryHook | None = None,
        password: str | Callable[[], str | Awaitable[str]] | None = None,
    ) -> Pool: ...
    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]: ...
    async def one[RetT](self, stmt: Executable[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    async def get[T: Table](self, table: type[T], pk_value: PgValue) -> T | None: ...
    async def insert[T: Table](self, row: T | Create[T]) -> T: ...
    async def insert_many[T: Table](self, rows: Sequence[T]) -> list[T]: ...
    async def update_versioned[T: Table](self, instance: T, patch: Patch[T]) -> T: ...
    async def json(self, stmt: Executable[object], *, mode: JsonMode = "client") -> bytes: ...
    async def json_one(self, stmt: Executable[object], *, mode: JsonMode = "client") -> bytes: ...
    async def arrow(self, stmt: Executable[object]) -> ArrowStream: ...
    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]: ...
    async def split_load[ParentT: Table](
        self,
        parent_stmt: Select[ParentT],
        *,
        relations: Sequence[SplitRelation[Any]],
        dedup: bool = True,
    ) -> SplitResult[ParentT]: ...
    async def explain(
        self,
        stmt: Executable[object],
        *,
        disable_seqscan: bool = True,
        analyze: bool = False,
        buffers: bool = False,
    ) -> ExplainPlan: ...
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[Transaction]: ...
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        max_attempts: int = 3,
        base_delay: float = 0.05,
        max_delay: float = 1.0,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> R: ...
    def pipeline(self) -> AbstractAsyncContextManager[Pipeline]: ...
    def read_only(self) -> ReadPool: ...
    def listen(self, channel: str, *extra_channels: str) -> AsyncGenerator[Listener]: ...
    async def notify(self, channel: str, payload: str = "") -> None: ...
    async def copy_from_arrow(
        self,
        table: type[Table],
        source: ArrowStreamExportable,
        *,
        columns: Sequence[Col[Any]] | None = None,
        on_error: Literal["stop", "ignore"] = "stop",
    ) -> int: ...
    async def copy_to_arrow(
        self,
        source: type[Table] | Select[Any],
        *,
        batch_size: int = 65536,
    ) -> ArrowStream: ...
    async def create_all(self, *tables: type[Table]) -> list[str]: ...
    def stats(self) -> PoolStats: ...
    def trace(self) -> AsyncGenerator[Trace]: ...
    async def close(self) -> None: ...
```

Async PostgreSQL 18+ connection pool backed by Tokio. Supports `async with await Pool.connect(...) as pool:`.

- **`pool_mode="transaction"`**: Enables PgBouncer transaction-pooling hygiene (omits startup `options`, injects `set_config('search_path', ..., true)` inside transactions, rejects `on_commit="delete_rows"`).
- **`one` / `one_or_none`**: Raise `NoResultError` (for `one`) or `MultipleResultsError` (for both).
- **`retry_transaction`**: Retries `RetryablePgError` (`40001`, `40P01`) with exponential backoff up to `max_attempts`.

### `ReadPool` {#ReadPool}

```python title="signature"
class ReadPool:
    async def all[RetT](self, stmt: ReadQuery[RetT]) -> list[RetT]: ...
    async def one[RetT](self, stmt: ReadQuery[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: ReadQuery[RetT]) -> RetT | None: ...
    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = "client") -> bytes: ...
    async def arrow(self, stmt: ReadQuery[object]) -> ArrowStream: ...
    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]: ...
```

Read-only view returned by `Pool.read_only()`. Statically restricts execution to `ReadQuery[RetT]` statements (`ty` / `mypy --strict` reject `Insert`, `Update`, `Delete`, and `Merge`).

### `PoolMode` {#PoolMode}

```python title="signature"
type PoolMode = Literal["direct", "transaction"]
```

Connection pooling mode: `"direct"` (default, direct PostgreSQL or session pooler) or `"transaction"` (PgBouncer / Supavisor transaction pooling). See [Cloud Postgres](../guide/cloud-postgres.md).

### `PoolStats` {#PoolStats}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PoolStats:
    max_size: int
    size: int
    idle: int
    in_use: int
    waiting: int
    prepared_cache_entries: int
```

Point-in-time snapshot of pool capacity, active/idle connections, waiter queue depth, and prepared statement cache size returned by `Pool.stats()`.

### `Connection` {#Connection}

```python title="signature"
class Connection:
    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
```

Dedicated session wrapper passed to `Pool.connect(..., after_connect=...)` for per-connection initialization.

---

## Transactions & Pipelining

### `Transaction` {#Transaction}

```python title="signature"
class Transaction:
    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]: ...
    async def one[RetT](self, stmt: Executable[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    def savepoint(self) -> AbstractAsyncContextManager[None]: ...
    async def commit(self) -> None: ...
    async def rollback(self) -> None: ...
```

Active read-write transaction context returned by `async with pool.transaction() as tx:`. Fuses lazy `BEGIN`, `local_settings` (`set_config(..., true)`), and `COMMIT` into minimal round-trips. Enforces `max_savepoints` (`SubtransactionLimitError`).

### `ReadTransaction` {#ReadTransaction}

```python title="signature"
class ReadTransaction:
    async def all[RetT](self, stmt: ReadQuery[RetT]) -> list[RetT]: ...
    async def one[RetT](self, stmt: ReadQuery[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: ReadQuery[RetT]) -> RetT | None: ...
```

Read-only transaction context returned by `pool.read_transaction(...)` or `pool.transaction(read_only=True)`. Statically restricts execution to `ReadQuery[RetT]`.

### `IsolationLevel` {#IsolationLevel}

```python title="signature"
class IsolationLevel(StrEnum):
    READ_COMMITTED = "READ COMMITTED"
    REPEATABLE_READ = "REPEATABLE READ"
    SERIALIZABLE = "SERIALIZABLE"
```

PostgreSQL transaction isolation level passed to `Pool.transaction(isolation=...)` and `Pool.retry_transaction(isolation=...)`.

### `Pipeline` {#Pipeline}

```python title="signature"
class Pipeline:
    def add[RetT](self, stmt: Executable[RetT]) -> PipeHandle[RetT]: ...
```

Batches multiple statements into a single PostgreSQL v3 `Sync` flush (1 RTT). Statements queued via `pipe.add(...)` resolve when the `async with pool.pipeline() as pipe:` block exits. See [Pipelining, Prepared & Streaming](../story/10_pipelining_prepared_stream.md).

### `PipeHandle` {#PipeHandle}

```python title="signature"
class PipeHandle[RetT]:
    def all(self) -> list[RetT]: ...
    def one(self) -> RetT: ...
    def one_or_none(self) -> RetT | None: ...
    def rows_affected(self) -> int: ...
```

Future-like result handle returned by `Pipeline.add(...)`. Read its hydrated rows after the `pipeline()` context manager completes.

---

## Streaming, Arrow & Split Loading

### `RowStream` {#RowStream}

```python title="signature"
class RowStream[RetT]:
    def __aiter__(self) -> AsyncIterator[RetT]: ...
```

Async iterator returned by `Pool.stream(...)`, fetching rows in server-side portal batches (`batch_size`) without buffering the entire result set in memory.

### `ArrowStream` {#ArrowStream}

```python title="signature"
class ArrowStream:
    def __arrow_c_stream__(self, requested_schema: object = None) -> object: ...
```

Zero-copy Arrow PyCapsule stream (`__arrow_c_stream__`) returned by `Pool.arrow(...)` and `Pool.copy_to_arrow(...)`. Consumed directly by Polars (`pl.from_arrow`), DuckDB, and PyArrow with minimal Python heap allocation. See [Arrow & Polars Analytics](../story/16_arrow_polars_analytics.md).

### `SplitResult` {#SplitResult}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SplitResult[ParentT: Table]:
    parents: list[ParentT]
    children: Mapping[str, Mapping[PgValue, list[Any]]]
```

Structured result returned by `Pool.split_load(...)`, avoiding N+1 queries and Cartesian row explosion by executing parent and child queries in a single pipelined round-trip. See [Nested Hydration](../story/field_notes_nested_hydration.md).

### `SplitRelation` {#SplitRelation}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SplitRelation[ChildT: Table]:
    name: str
    child_table: type[ChildT]
    fk_col: Col[Any]
    order_by: tuple[OrderSpec, ...] = ()
```

Descriptor defining a child relation for `Pool.split_load(...)`.

---

## LISTEN / NOTIFY

### `Listener` {#Listener}

```python title="signature"
class Listener:
    def __aiter__(self) -> AsyncIterator[Notification]: ...
    async def listen(self, channel: str) -> None: ...
    async def unlisten(self, channel: str) -> None: ...
```

Dedicated PostgreSQL `LISTEN` session returned by `async with pool.listen(...) as listener:`.

### `Notification` {#Notification}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Notification:
    pid: int
    channel: str
    payload: str
```

Payload delivered by PostgreSQL `NOTIFY` and yielded by `Listener`.

---

## Explain, Trace, Telemetry & Doctor

### `ExplainPlan` {#ExplainPlan}

```python title="signature"
class ExplainPlan:
    sql: str
    raw_json: str
    root: PlanNode
    def summary(self) -> str: ...
```

Parsed PostgreSQL `EXPLAIN (FORMAT JSON)` plan returned by `Pool.explain(...)`. See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `PlanNode` {#PlanNode}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PlanNode:
    node_type: str
    relation_name: str | None
    index_name: str | None
    startup_cost: float
    total_cost: float
    plan_rows: int
    plans: tuple[PlanNode, ...]
```

Typed node in an `ExplainPlan` tree.

### `Trace` {#Trace}

```python title="signature"
class Trace:
    rtts: int
    flushes: list[WireFlushInfo]
    statements: list[ExecutedStmtInfo]
```

Wire-level execution trace captured by `async with pool.trace() as tr:`. Records exact round-trip count (`tr.rtts`), wire flushes, and executed statements for deterministic 1-RTT assertions.

### `WireFlushInfo` {#WireFlushInfo}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class WireFlushInfo:
    statement_count: int
    elapsed_ms: float
```

Metadata for a single PostgreSQL wire `Sync` flush recorded inside `Trace.flushes`.

### `ExecutedStmtInfo` {#ExecutedStmtInfo}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ExecutedStmtInfo:
    sql: str
    shape_hash: int
    prepared_hit: bool
    rows: int
    rows_affected: int
    op_tag: str | None
```

Per-statement execution metadata recorded inside `Trace.statements`.

### `TelemetryHook` {#TelemetryHook}

```python title="signature"
class TelemetryHook(Protocol):
    def on_query_end(self, info: ExecutedStmtInfo, *, elapsed_ms: float) -> None: ...
    def on_wire_flush(self, info: WireFlushInfo) -> None: ...
```

Zero-dependency observability protocol passed to `Pool.connect(..., telemetry=...)`, `Pool.set_telemetry(...)`, or `pgdorm.runtime.set_telemetry(...)` (module-level default hook). See [Web API & Telemetry](../story/18_web_api_and_telemetry.md).

### `doctor` {#doctor}

```python title="signature"
async def doctor(dsn: str, *, pool_mode: PoolMode = "direct") -> DoctorReport: ...
```

Connects to `dsn` and runs non-destructive PostgreSQL 18+ readiness checks (server version, TLS, SCRAM channel binding, pooler compatibility, and `search_path`). Returns a `DoctorReport`.

### `DoctorReport` {#DoctorReport}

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

Structured diagnostic report returned by `doctor(...)`.

### `DoctorCheck` {#DoctorCheck}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorCheck:
    name: str
    status: CheckStatus
    detail: str
    remediation: str | None
```

Individual check result inside `DoctorReport.checks`.

### `CheckStatus` {#CheckStatus}

```python title="signature"
type CheckStatus = Literal["ok", "warn", "fail"]
```

Outcome status of a `DoctorCheck`.

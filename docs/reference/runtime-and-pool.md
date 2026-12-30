# Runtime & Pool

The `pgdorm` runtime executes compiled queries over async `psycopg` / `libpq 18+` connections with `autocommit=True` 1-RTT `conn.pipeline()` batching, prepared statement caching, server-side decorrelated CTE JSON aggregation (`JsonMode.SERVER` default), and structured diagnostics.

See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md), [Pipelining, Prepared & Streaming](../story/10_pipelining_prepared_stream.md), and [Web API & Telemetry](../story/18_web_api_and_telemetry.md).

---

## Pools & Connections

### `PoolConfig` {#PoolConfig}

<!-- dorm:sig pgdorm:PoolConfig -->
<!-- /dorm:sig -->

Immutable connection-pool tuning, startup timeouts, and authentication configuration (`acquire_timeout`, `idle_timeout`, `max_lifetime`, `statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout`, `max_queries`, `max_waiting`, `prepare_threshold`, `application_name`, `password`, `after_connect`, `test_before_acquire`) passed via `config=` to `Pool.connect()` and `ReadPool.connect()`.

- **Startup & session timeouts**: `statement_timeout`, `lock_timeout`, and `idle_in_transaction_session_timeout` are applied automatically when each physical connection opens (or injected transaction-locally under `PoolMode.TRANSACTION`).

- **Native libpq 18+ OAuth & IAM token rotation**: Pass `oauth_issuer`, `oauth_client_id`, and `oauth_scope` directly in the PostgreSQL DSN (handled by `libpq 18+`), or pass a zero-argument sync/async callback via `PoolConfig(password=...)` with `max_lifetime` for short-lived IAM/OAuth tokens.
- **Unix & Linux abstract Unix sockets**: Pass filesystem socket directories (`?host=/var/run/postgresql&port=5432`) or Linux abstract Unix socket namespaces prefixed with `@` (`?host=@/path` or `?host=@`), resolving `.s.PGSQL.<port>` automatically.

See [Cloud & Managed Postgres](../guide/cloud-postgres.md).

### `Pool` {#Pool}

<!-- dorm:sig pgdorm:Pool -->
<!-- /dorm:sig -->

Async PostgreSQL connection pool built on `psycopg` and `libpq 18+` with 1-RTT `autocommit=True` `conn.pipeline()` execution. Supports `async with await Pool.connect(...) as pool:`.

- **`pool_mode=pgd.enums.PoolMode.TRANSACTION`**: Enables PgBouncer transaction-pooling hygiene (omits startup `options`, injects `set_config('search_path', ..., true)` inside transactions, rejects `temp=pgd.enums.OnCommit.DELETE_ROWS`).
- **Unified `insert(rows)` & automatic `xmin` optimistic locking**: `pool.insert(row_or_rows)` accepts either a single row/`Create[T]` or a sequence (compiling to `UNNEST`), while `pool.update(instance, patch)` and `pool.delete(instance)` automatically guard against concurrent edits using `instance.xmin` (`OptimisticLockError` on mismatch) whenever the instance was loaded with `xmin`.
- **`one` / `one_or_none`**: Raise `NoResultError` (for `one`) or `MultipleResultsError` (for both).
- **`retry_transaction`**: Retries `RetryablePgError` (`40001`, `40P01`) with exponential backoff up to `max_attempts`.
- **Unified caller-relative `stmt_index`**: When any multi-statement batch fails on `Pool`, `Transaction`, or a `Pipeline` (including under `--pgdorm-sql-cov` shadow probing), `PostgresError.stmt_index` reports the 0-based index of the caller's failing statement — invisible `BEGIN`, `set_config`, `SAVEPOINT`, and coverage-probe frames never shift the index, and single-statement calls always report `stmt_index=None`.

### `ReadPool` {#ReadPool}

<!-- dorm:sig pgdorm.typing:ReadPool -->
<!-- /dorm:sig -->

Read-only view returned by `Pool.read_only()`. Statically restricts execution to `ReadQuery[RetT]` statements (type checkers reject `Insert`, `Update`, `Delete`, and `Merge`). Import `ReadPool` (along with `ReadPipeline` and `ReadTransaction`) from `pgdorm.typing` when annotating read-only helper functions (`from pgdorm.typing import ReadPool, ReadPipeline, ReadTransaction`).

### `ScopedPool` {#ScopedPool}

<!-- dorm:sig pgdorm:ScopedPool -->
<!-- /dorm:sig -->

Zero-cost, PgBouncer-safe read-write pool view returned by `Pool.as_role(role, local_settings=...)`. Fuses `BEGIN`, `set_config('role', ..., true)`, transaction-local settings, query, and `COMMIT` into 1 RTT. See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `ScopedReadPool` {#ScopedReadPool}

<!-- dorm:sig pgdorm:ScopedReadPool -->
<!-- /dorm:sig -->

Zero-cost, PgBouncer-safe read-only pool view returned by `ReadPool.as_role(...)` or `ScopedPool.read_only()`. Statically enforces read-only queries under a declarative `pgd.Role` in 1 RTT. See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `PoolMode` {#PoolMode}

<!-- dorm:sig pgdorm.typing:PoolMode -->
<!-- /dorm:sig -->

Connection pooling mode: `"direct"` (default, direct PostgreSQL or session pooler) or `"transaction"` (PgBouncer / Supavisor transaction pooling). See [Cloud Postgres](../guide/cloud-postgres.md).

### `PoolStats` {#PoolStats}

<!-- dorm:sig pgdorm.typing:PoolStats -->
<!-- /dorm:sig -->

Point-in-time snapshot of pool capacity, active/idle connections, waiter queue depth, and prepared statement cache size returned by `Pool.stats()`.

### `Connection` {#Connection}

<!-- dorm:sig pgdorm.typing:Connection -->
<!-- /dorm:sig -->

Dedicated session wrapper passed to `Pool.connect(..., config=pgd.PoolConfig(after_connect=...))` for per-connection initialization.

### `DualPool` {#DualPool}

<!-- dorm:sig pgdorm:DualPool -->
<!-- /dorm:sig -->

Paired connection pool manager for PgBouncer and transaction-pooler deployments: opens `tx` (`PoolMode.TRANSACTION`) for everyday request queries and `direct` (`PoolMode.DIRECT`) for `LISTEN`/`NOTIFY`, advisory locks, `pgd.doctor(...)`, and migrations. See [Production Apps & Wiring](../guide/production-apps.md#pgbouncer-deployments-pgddualpool).

### `DualPoolStats` {#DualPoolStats}

<!-- dorm:sig pgdorm.typing:DualPoolStats -->
<!-- /dorm:sig -->

Combined `PoolStats` snapshot returned by `DualPool.stats()`, exposing separate `.tx` and `.direct` pool counters.

### `RetryPolicy` {#RetryPolicy}

<!-- dorm:sig pgdorm:RetryPolicy -->
<!-- /dorm:sig -->

Immutable retry and exponential-backoff configuration (`max_attempts`, `base_delay`, `max_delay`) passed to `Pool.retry_transaction(..., retry=pgd.RetryPolicy(...))` for transient PostgreSQL `40001` / `40P01` failures. See [House Rules & Error Fixes](../guide/house-rules-and-errors.md).

### `TxOptions` {#TxOptions}

<!-- dorm:sig pgdorm:TxOptions -->
<!-- /dorm:sig -->

Immutable transaction configuration (`isolation`, `read_only`, `deferrable`, `local_settings`, `max_savepoints`, `role`, plus `statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout`, and client wall-clock `timeout` accepting `int | float | Decimal | timedelta`) passed to `Pool.transaction(...)`, `Pool.read_transaction(...)`, and `Pool.retry_transaction(...)`. See [Multitenancy & RLS](../story/14_multitenancy_rls.md).

### `ExplainOptions` {#ExplainOptions}

<!-- dorm:sig pgdorm:ExplainOptions -->
<!-- /dorm:sig -->

Immutable `EXPLAIN` configuration (`disable_seqscan=True`, `analyze=False`, `buffers=False`, `generic_plan=False`, `local_settings=None`, `role=None`) passed to `Pool.explain(...)` and `ReadTransaction.explain(...)`. See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `StageOptions` {#StageOptions}

<!-- dorm:sig pgdorm:StageOptions -->
<!-- /dorm:sig -->

Immutable ephemeral staging configuration (`index_on=()`, `analyze=True`, `by_name=False`, `exclude=()`) passed to `Pipeline.stage(...)` for 1-RTT `pg_temp` bulk staging. See [Staging & MERGE Import](../story/13_staging_and_merge_import.md).

---

## Transactions & Pipelining

### `Transaction` {#Transaction}

<!-- dorm:sig pgdorm:Transaction -->
<!-- /dorm:sig -->

Active read-write transaction context returned by `async with pool.transaction() as tx:`. Fuses lazy `BEGIN`, `local_settings` (`set_config(..., true)`), and `COMMIT` into minimal round-trips. Enforces `max_savepoints` (`SubtransactionLimitError`). Concurrent awaits on the same `Transaction` (for example via `asyncio.gather(tx.all(q1), tx.all(q2))`) are serialized safely over the underlying connection rather than running in parallel; use `tx.pipeline()` to execute multiple statements in a single round-trip.

- **`tx.iterate_keyed(state_table, *, seed=..., step=..., max_rounds=64)`**: Executes pure-SQL keyed fixpoint recursion (`USING KEY` semantics) inside a keyed `pg_temp` table (`temp=pgd.enums.OnCommit.DROP` with at least one `pgd.pk()` column). Runs fused 1-RTT pipeline rounds until every DML statement targeting `state_table` reports `rows_affected == 0`, returning a `KeyedFixpointResult`. Because each round runs as a separate SQL statement (unlike a single-statement `WITH RECURSIVE ... USING KEY`), PostgreSQL's default `READ COMMITTED` isolation takes a fresh MVCC snapshot on every round — wrap `tx.iterate_keyed(...)` in `pool.transaction(pgd.TxOptions(isolation=pgd.enums.IsolationLevel.REPEATABLE_READ))` when concurrent writers exist and all rounds must observe one consistent database state. Under `PoolMode.TRANSACTION` (PgBouncer), `state_table` must use `temp=pgd.enums.OnCommit.DROP` (rejects `OnCommit.DELETE_ROWS` with `QueryBuildError`). Re-running with a non-`None` `seed` in the same transaction resets `state_table` automatically; pass `seed=None` to continue from pre-staged rows. Raises `QueryBuildError` if convergence is not reached within `max_rounds`. See [Graph Topology & Paths](../cookbook/graph-topology-and-paths.md) and [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md).

### `KeyedFixpointResult` {#KeyedFixpointResult}

<!-- dorm:sig pgdorm.typing:KeyedFixpointResult -->
<!-- /dorm:sig -->

Convergence summary returned by `Transaction.iterate_keyed(...)`, exposing the keyed `pg_temp` `table`, executed `rounds`, cumulative `total_updates` across tracked state-table DML statements, and final `row_count`.

### `ReadTransaction` {#ReadTransaction}

<!-- dorm:sig pgdorm.typing:ReadTransaction -->
<!-- /dorm:sig -->

Read-only transaction context returned by `pool.read_transaction(...)` or `pool.transaction(read_only=True)`. Statically restricts execution to `ReadQuery[RetT]`.

### `IsolationLevel` {#IsolationLevel}

<!-- dorm:sig pgdorm.typing:IsolationLevel -->
<!-- /dorm:sig -->

PostgreSQL transaction isolation level configured on `pgd.TxOptions(isolation=...)` and passed to `Pool.transaction(...)` and `Pool.retry_transaction(...)`.

### `TableLockMode` {#TableLockMode}

<!-- dorm:sig pgdorm.typing:TableLockMode -->
<!-- /dorm:sig -->

PostgreSQL table lock mode passed to `Transaction.lock(...)` and `Pipeline.lock(...)`. Always pair with `timeout=` or `nowait=True`; `ACCESS_EXCLUSIVE` also requires `reason=...`.

### `Pipeline` {#Pipeline}

<!-- dorm:sig pgdorm.typing:Pipeline -->
<!-- /dorm:sig -->

Batches multiple statements into a single PostgreSQL v3 `Sync` flush (1 RTT). Statements queued via `pipe.add(...)` resolve when the `async with pool.pipeline() as pipe:` block exits. For read-only pipelines returned by `ReadPool.pipeline()` or `ReadTransaction.pipeline()`, annotate parameters with `from pgdorm.typing import ReadPipeline`. See [Pipelining, Prepared & Streaming](../story/10_pipelining_prepared_stream.md).

### `PipeHandle` {#PipeHandle}

<!-- dorm:sig pgdorm.typing:PipeHandle -->
<!-- /dorm:sig -->

Future-like result handle returned by `Pipeline.add(...)`. Read its hydrated rows after the `pipeline()` context manager completes.

---

## Streaming

### `RowStream` {#RowStream}

<!-- dorm:sig pgdorm.typing:RowStream -->
<!-- /dorm:sig -->

Async iterator returned by `Pool.stream(...)`, `ReadPool.stream(...)`, and `Transaction.stream(...)`. Each iteration yields a **batch (`list[Row]`)** of up to `batch_size` rows fetched from a server-side PostgreSQL portal — not individual rows (`async for batch in pool.stream(stmt, batch_size=500): for row in batch: ...`) — without buffering the entire result set in memory.

## LISTEN / NOTIFY

### `Channel` {#Channel}

<!-- dorm:sig pgdorm:Channel -->
<!-- /dorm:sig -->

Typed PostgreSQL `LISTEN`/`NOTIFY` channel descriptor binding a validated channel name to a payload type (default `str`, or a Pydantic `BaseModel`, dataclass, `TypedDict`, or discriminated union). Required by `pool.notify(channel, payload)` and multi-channel `pool.listen(ch1, ch2, ...)` (bare string channel names are rejected).

### `Listener` {#Listener}

<!-- dorm:sig pgdorm.typing:Listener -->
<!-- /dorm:sig -->

Dedicated PostgreSQL `LISTEN` session returned by `async with pool.listen(...) as listener:`. On initial subscribe and after every reconnect, `Listener` pipelines `SELECT pg_backend_pid()` in the same 1-RTT burst as `LISTEN` and compares it against the connection handshake's `BackendKeyData` PID; if they differ (the standard signature of PgBouncer transaction pooling), it closes the connection immediately and raises `RuntimeError` pointing to `DualPool`. (Poolers that happen to forward the real backend PID cannot be distinguished by PID alone, so configure `pool_mode=PoolMode.TRANSACTION` or `DualPool` explicitly in production.)

### `Notification` {#Notification}

<!-- dorm:sig pgdorm.typing:Notification -->
<!-- /dorm:sig -->

Payload delivered by PostgreSQL `NOTIFY` and yielded by `Listener` alongside `ListenGap`.

### `ListenGap` {#ListenGap}

<!-- dorm:sig pgdorm:ListenGap -->
<!-- /dorm:sig -->

Marker yielded immediately after an `auto_reconnect=True` listener reconnects and re-subscribes to its channels, before any subsequent `Notification`.

> [!IMPORTANT]
> **Reliable `LISTEN`/`NOTIFY` pattern:**
> 1. Open `async with pool.listen(channel, auto_reconnect=True) as listener:` **first** (`LISTEN` is active before reading state).
> 2. Read the current durable state from your tables.
> 3. Consume `async for event in listener:` (or `await listener.recv(timeout=...)`): on `isinstance(event, pgd.ListenGap)`, re-read the durable state from your tables because PostgreSQL does not buffer `NOTIFY` during a disconnect; on `Notification`, apply the incremental update.
> 4. With `auto_reconnect=False` (the default), a lost connection raises `pgd.errors.WireTransportError` in both `recv()` and `async for` (`None` from `recv(timeout=...)` strictly means timeout, and `async for` ends normally only after `close()`).

---

## Explain, Trace, Telemetry & Doctor

### `ExplainPlan` {#ExplainPlan}

<!-- dorm:sig pgdorm.typing:ExplainPlan -->
<!-- /dorm:sig -->

Parsed PostgreSQL `EXPLAIN (FORMAT JSON)` plan returned by `Pool.explain(...)`, `ReadPool.explain(...)`, `Transaction.explain(...)`, and `ScopedPool.explain(...)`. Exposes structural plan assertions (`assert_no_seq_scan`, `assert_uses_index`, `assert_index_only_scan`), a cost- and timing-free `format_structure()` tree for Syrupy snapshots, and optional runtime timing/buffer counters (`planning_time_ms`, `execution_time_ms`, `actual_rows`, `shared_hit_blocks`, `shared_read_blocks`, `temp_read_blocks`, `temp_written_blocks`, `assert_no_temp_spill()`) when run with `ExplainOptions(analyze=True, buffers=True)`. See [Planner Guardrails](../guide/house-rules-and-errors.md#planner-guardrails-poolexplain) and [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `PlanNode` {#PlanNode}

<!-- dorm:sig pgdorm.typing:PlanNode -->
<!-- /dorm:sig -->

Typed node in an `ExplainPlan` tree, including optional `ANALYZE` / `BUFFERS` metrics (`startup_cost`, `plan_rows`, `plan_width`, `actual_rows`, `actual_loops`, `actual_total_time_ms`, `rows_removed_by_filter`, `heap_fetches`, `shared_hit_blocks`, `shared_read_blocks`, `temp_read_blocks`, `temp_written_blocks`).

### `ExplainPolicy` {#ExplainPolicy}

<!-- dorm:sig pgdorm:ExplainPolicy -->
<!-- /dorm:sig -->

Declarative query-plan guardrail policy (`forbid_seq_scan`, `forbid_temp_spill`, `max_total_cost`, `except_tables`) evaluated by `ExplainPlan.policy_violations(...)`, `ExplainPlan.assert_policy(...)`, and `pgdorm.testing.vet_plans(...)`.

### `Trace` {#Trace}

<!-- dorm:sig pgdorm.typing:Trace -->
<!-- /dorm:sig -->

Wire-level execution trace captured by `async with pool.trace() as tr:`. Records exact round-trip count (`tr.rtts`), wire flushes, and executed statements for deterministic 1-RTT assertions. Pass `per_statement_timing=True` (or set `per_statement_timing = True` on a `TelemetryHook`) to emit libpq `send_flush_request()` after each pipelined statement and populate `ExecutedStmtInfo.wall_us`.

### `NPlusOnePattern` {#NPlusOnePattern}

<!-- dorm:sig pgdorm.typing:NPlusOnePattern -->
<!-- /dorm:sig -->

Structured N+1 pattern entry returned by `Trace.n_plus_1_patterns()`.

### `WireFlushInfo` {#WireFlushInfo}

<!-- dorm:sig pgdorm.typing:WireFlushInfo -->
<!-- /dorm:sig -->

Metadata for a single PostgreSQL wire `Sync` flush recorded inside `Trace.flushes`. Flushes executed inside a transaction share a monotonic `tx_id` (and `attempt` `1, 2, ...` inside `retry_transaction()`, keeping the same `tx_id` across retries so every flush of a retried transaction can be grouped together); standalone queries have `tx_id=None` and `attempt=None`.

### `ExecutedStmtInfo` {#ExecutedStmtInfo}

<!-- dorm:sig pgdorm.typing:ExecutedStmtInfo -->
<!-- /dorm:sig -->

Per-statement execution metadata recorded inside `Trace.statements`. When `per_statement_timing=True` is enabled on a `TelemetryHook` or `pool.trace(per_statement_timing=True)`, `wall_us` reports each statement's result arrival delta in microseconds (measured from libpq flush-request arrival timestamps — small fast results that share a single network packet cannot be separated below packet granularity). When disabled (the default), `wall_us` is `None` with zero extra wire overhead.

### `TelemetryHook` {#TelemetryHook}

<!-- dorm:sig pgdorm.typing:TelemetryHook -->
<!-- /dorm:sig -->

Zero-dependency observability protocol passed to `Pool.connect(..., telemetry=...)`, `Pool.set_telemetry(...)`, or `pgdorm.runtime.set_telemetry(...)` (module-level default hook). See [Web API & Telemetry](../story/18_web_api_and_telemetry.md).

### `doctor` {#doctor}

<!-- dorm:sig pgdorm:doctor -->
<!-- /dorm:sig -->

Runs non-destructive PostgreSQL readiness checks against `pool` (server version, TLS, SCRAM channel binding, pooler compatibility, `search_path`, optional `write_probe=True` round-trip, and a 1-RTT `schema_contract` `Describe` check whenever `PoolConfig(registry=...)` is bound). Returns a `DoctorReport`.

### `DoctorReport` {#DoctorReport}

<!-- dorm:sig pgdorm.typing:DoctorReport -->
<!-- /dorm:sig -->

Structured diagnostic report returned by `doctor(...)`.

### `DoctorCheck` {#DoctorCheck}

<!-- dorm:sig pgdorm.typing:DoctorCheck -->
<!-- /dorm:sig -->

Individual check result inside `DoctorReport.checks`.

### `CheckStatus` {#CheckStatus}

<!-- dorm:sig pgdorm.typing:CheckStatus -->
<!-- /dorm:sig -->

Outcome status of a `DoctorCheck`.


# Errors & Linters

`pgdorm` separates client-side build/lint errors from server-side PostgreSQL protocol errors, mapping PostgreSQL SQLSTATE codes directly onto typed Python exception classes in the binary wire layer.

See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md) for retry loops with `RetryablePgError` and `OptimisticLockError`, and [Joins & Folios](../story/05_joins_and_folios.md) for `JoinLintError`.

## Master SQLSTATE & Retryability Matrix

| Exception | Base Class | PostgreSQL SQLSTATE(s) | Retryable? |
| :--- | :--- | :--- | :--- |
| `UniqueViolationError` | `IntegrityError` | `23505` | No |
| `ForeignKeyViolationError` | `IntegrityError` | `23503` | No |
| `NotNullViolationError` | `IntegrityError` | `23502` | No |
| `CheckViolationError` | `IntegrityError` | `23514` | No |
| `ExclusionViolationError` | `IntegrityError` | `23P01` | No |
| `RestrictViolationError` | `IntegrityError` | `23001` | No |
| `IntegrityError` | `PostgresError` | `23***` (other class 23) | No |
| `RetryablePgError` | `PostgresError` | `40001` (serialization failure), `40P01` (deadlock detected) | **Yes** (`Pool.retry_transaction`) |
| `LockNotAvailableError` | `PostgresError` | `55P03` | Application-dependent |
| `QueryCanceledError` | `PostgresError` | `57014` | Application-dependent |
| `ReadOnlyTransactionError` | `PostgresError` | `25006` | No |
| `InsufficientPrivilegeError` | `PostgresError` | `42501` | No |
| `InFailedSqlTransactionError` | `PostgresError` | `25P02` | No (rollback / savepoint) |
| `DatumVersionMismatchError` | `PostgresError` | `22P07` (`datum_version_mismatch`) | No |
| `ConnectionLostError` | `PgdormError` | Lost connection (`WireTransportError` or `AdminShutdownError`) | Only for read-only / idempotent ops (check `OutcomeUnknownError` first) |
| `AdminShutdownError` | `PostgresError`, `ConnectionLostError` | `57P01`, `57P02`, `57P03` | Reconnect / retry idempotent ops |
| `WireTransportError` | `ConnectionLostError`, `RuntimeError` | Invalid DSN, TLS failure, or broken TCP/wire connection | Only for read-only / idempotent ops |
| `WireTimeoutError` | `WireTransportError`, `TimeoutError` | Wire / statement deadline exceeded | Only for read-only / idempotent ops |
| `PoolTimeoutError` | `PgdormError`, `TimeoutError` | Pool connection acquire timeout (`acquire_timeout`) | Backoff & retry |
| `OutcomeUnknownError` | `WireTransportError` | Transport drop after sending `COMMIT` / write | Inspect DB state before retrying |
| `OnCommitError` | `PgdormError`, `ExceptionGroup` | One or more `tx.on_commit(...)` hooks failed after commit | No (DB commit already succeeded) |
| `TooManyRequestsError` | `PgdormError`, `RuntimeError` | Pool wait queue full (`max_waiting`) | Backoff & retry |
| `SubtransactionLimitError` | `PgdormError`, `RuntimeError` | Client/runtime savepoint guard (`max_savepoints`) | No |
| `StreamInterruptedError` | `PgdormError`, `RuntimeError` | Active `tx.stream()` closed early by another statement on the same tx | No |

---

## Client & Linter Errors

### `errors` {#errors}

<!-- dorm:sig pgdorm:errors -->
<!-- /dorm:sig -->

Submodule namespace (`pgd.errors` / `pgdorm.errors`) exporting all client-side `PgdormError` linters and typed PostgreSQL SQLSTATE exception classes.

### `PgdormError` {#PgdormError}

<!-- dorm:sig pgdorm.errors:PgdormError -->
<!-- /dorm:sig -->

Base class for all client-side `pgdorm` exceptions (schema linting, query building, join linting, unsafe DML guards, result cardinality, and optimistic locking).

### `SchemaLintError` {#SchemaLintError}

<!-- dorm:sig pgdorm.errors:SchemaLintError -->
<!-- /dorm:sig -->

Raised when a `Table` or `TypeTable` definition violates `pgdorm` schema invariants: explicit table name overrides, missing own-PK (`<table_name>_id`), `TypeTable` naming/code rules, duplicate physical tables/indexes/constraints across a schema set, string discriminators, empty (`""`) or NUL-byte `comment=` strings on tables/columns (PostgreSQL conflates `''` with `NULL`), or referencing a `VIRTUAL` generated column inside a partial `Index(where=...)` or `Exclude(where=...)` predicate (which PostgreSQL rejects at DDL time). See [Column Types & DDL](../story/04_column_types_and_ddl.md).

### `JoinLintError` {#JoinLintError}

<!-- dorm:sig pgdorm.errors:JoinLintError -->
<!-- /dorm:sig -->

Raised during `Select.join(...)` when a join is ambiguous (multiple FKs between tables without an explicit `on=`), violates `require_using=True`, or traverses an unindexed FK without `.allow_seq_scan(reason=...)`. See [Joins & Folios](../story/05_joins_and_folios.md).

### `QueryBuildError` {#QueryBuildError}

<!-- dorm:sig pgdorm.errors:QueryBuildError -->
<!-- /dorm:sig -->

Raised when a query or DML builder is misconfigured (e.g., invalid projection, mismatched set-op arity, invalid `RETURNING` target, or PostgreSQL-illegal row-level locks `.for_update()` / `.for_share()` combined with a scalar `SELECT` without `FROM`, `DISTINCT` / `DISTINCT ON`, `GROUP BY`, `HAVING`, aggregate/window functions, or any `SetOp` combinator such as `UNION` / `INTERSECT` / `EXCEPT`).

### `EmptyPatchError` {#EmptyPatchError}

<!-- dorm:sig pgdorm.errors:EmptyPatchError -->
<!-- /dorm:sig -->

Subclasses `QueryBuildError`. Raised when an empty `Patch[T]` (zero dirty fields) is passed to `Update.patch(...)` or `Pool.update(...)`. Map this error to HTTP `400` / `422` at the API boundary (or guard `if not body:` to return the unchanged row) while leaving generic `QueryBuildError` bugs as `500`. See [Production Apps & Wiring](../guide/production-apps.md#1-fastapi-starlette-lifespan-typed-responses-http-error-mapping).

### `UnsafeDmlError` {#UnsafeDmlError}

<!-- dorm:sig pgdorm.errors:UnsafeDmlError -->
<!-- /dorm:sig -->

Raised when compiling or executing an `update(...)` or `delete(...)` without a `.where(...)` clause unless `.allow_full_table(reason=...)` was explicitly declared. See [Patch & Returning](../story/02_patch_and_returning.md).

### `NoResultError` {#NoResultError}

<!-- dorm:sig pgdorm.errors:NoResultError -->
<!-- /dorm:sig -->

Raised by `Pool.one(...)`, `Transaction.one(...)`, and `Pool.json_one(...)` when the query returns zero rows.

### `MultipleResultsError` {#MultipleResultsError}

<!-- dorm:sig pgdorm.errors:MultipleResultsError -->
<!-- /dorm:sig -->

Raised by `.one(...)`, `.one_or_none(...)`, and `.json_one(...)` when the query returns more than one row.

### `OptimisticLockError` {#OptimisticLockError}

<!-- dorm:sig pgdorm.errors:OptimisticLockError -->
<!-- /dorm:sig -->

Raised by `Pool.update(...)` / `Pool.delete(...)` (and `Transaction` / `Pipeline`) on `optimistic_lock=True` tables when the row exists but its PostgreSQL `xmin` no longer matches, indicating a concurrent modification (HTTP `409`). See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md) and [Optimistic Concurrency & Relational Set Algebra](../cookbook/optimistic_concurrency_and_algebra.md).

---

## PostgreSQL Wire & SQLSTATE Errors

### `PostgresError` {#PostgresError}

<!-- dorm:sig pgdorm.errors:PostgresError -->
<!-- /dorm:sig -->

Base exception for all errors returned by PostgreSQL over the v3 wire protocol, as well as wire-level version and feature gates (connecting to an unsupported PostgreSQL version or executing a feature that requires a newer PostgreSQL major version). For server `ErrorResponse` errors, exposes structured diagnostic fields (`sqlstate`, `message`, `detail`, `hint`, `constraint`, `table`, `column`).

> [!WARNING]
> **`secret=True` columns and `err.detail`:** `str(err)`, `repr(err)`, and Python tracebacks never expose bound parameters or `secret=True` values. However, PostgreSQL's raw server diagnostic field `err.detail` (for example `Failing row contains (...)` on `NOT NULL`, `CHECK`, or `UNIQUE` violations) contains server-formatted row text verbatim. Do not log `err.detail` unredacted for tables that declare `secret=True` columns.

### `IntegrityError` {#IntegrityError}

<!-- dorm:sig pgdorm.errors:IntegrityError -->
<!-- /dorm:sig -->

Base class for PostgreSQL class `23` integrity constraint violations.

### `UniqueViolationError` {#UniqueViolationError}

<!-- dorm:sig pgdorm.errors:UniqueViolationError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23505` (`unique_violation`). Raised when an `INSERT`, `UPDATE`, or `MERGE` violates a unique index or primary key constraint.

### `ForeignKeyViolationError` {#ForeignKeyViolationError}

<!-- dorm:sig pgdorm.errors:ForeignKeyViolationError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23503` (`foreign_key_violation`). Raised when a referenced parent key does not exist or a referenced row cannot be deleted/updated.

### `NotNullViolationError` {#NotNullViolationError}

<!-- dorm:sig pgdorm.errors:NotNullViolationError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23502` (`not_null_violation`). Raised when a `NOT NULL` column receives `NULL`.

### `CheckViolationError` {#CheckViolationError}

<!-- dorm:sig pgdorm.errors:CheckViolationError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23514` (`check_violation`). Raised when a row fails a `CHECK` constraint.

### `ExclusionViolationError` {#ExclusionViolationError}

<!-- dorm:sig pgdorm.errors:ExclusionViolationError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23P01` (`exclusion_violation`). Raised when a row conflicts with an `EXCLUDE` constraint (such as `TemporalUnique` overlapping ranges). See [Temporal Bookings](../story/06_temporal_bookings.md).

### `RestrictViolationError` {#RestrictViolationError}

<!-- dorm:sig pgdorm.errors:RestrictViolationError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23001` (`restrict_violation`). Raised when a `RESTRICT` referential action prevents a delete or update.

### `RetryablePgError` {#RetryablePgError}

<!-- dorm:sig pgdorm.errors:RetryablePgError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `40001` (`serialization_failure`) or `40P01` (`deadlock_detected`). Automatically caught and retried with exponential backoff by `Pool.retry_transaction(...)`. See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

### `LockNotAvailableError` {#LockNotAvailableError}

<!-- dorm:sig pgdorm.errors:LockNotAvailableError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `55P03` (`lock_not_available`). Raised when a `FOR UPDATE NOWAIT` or `lock_timeout` expires before acquiring a lock.

### `QueryCanceledError` {#QueryCanceledError}

<!-- dorm:sig pgdorm.errors:QueryCanceledError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `57014` (`query_canceled`). Raised when a statement is canceled by `statement_timeout`, `.timeout(...)`, or `pg_cancel_backend`.

### `ReadOnlyTransactionError` {#ReadOnlyTransactionError}

<!-- dorm:sig pgdorm.errors:ReadOnlyTransactionError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `25006` (`read_only_sql_transaction`). Raised when a write statement executes inside a `READ ONLY` transaction or against a read-only replica.

### `InsufficientPrivilegeError` {#InsufficientPrivilegeError}

<!-- dorm:sig pgdorm.errors:InsufficientPrivilegeError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `42501` (`insufficient_privilege`). Raised when the connected role lacks privileges or fails an RLS policy check. See [Multitenancy & RLS](../story/14_multitenancy_rls.md).

### `DatumVersionMismatchError` {#DatumVersionMismatchError}

<!-- dorm:sig pgdorm.errors:DatumVersionMismatchError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `22P07` (`datum_version_mismatch`). Raised when PostgreSQL rejects a serialized datum whose internal format version does not match the server's expected format.

### `AdminShutdownError` {#AdminShutdownError}

<!-- dorm:sig pgdorm.errors:AdminShutdownError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `57P01` (`admin_shutdown`), `57P02` (`crash_shutdown`), or `57P03` (`cannot_connect_now`). Indicates server shutdown or restart.

### `TooManyRequestsError` {#TooManyRequestsError}

<!-- dorm:sig pgdorm.errors:TooManyRequestsError -->
<!-- /dorm:sig -->

Inherits from `PgdormError` and `RuntimeError`. Raised when the connection pool wait queue reaches `max_waiting` and rejects additional waiters (load shedding).

### `SubtransactionLimitError` {#SubtransactionLimitError}

<!-- dorm:sig pgdorm.errors:SubtransactionLimitError -->
<!-- /dorm:sig -->

Inherits from `PgdormError` and `RuntimeError`. Raised when a transaction exceeds `max_savepoints` (default `64`), protecting PostgreSQL from subtransaction overflow (`SubtransControlLock` contention).

### `StreamInterruptedError` {#StreamInterruptedError}

<!-- dorm:sig pgdorm.errors:StreamInterruptedError -->
<!-- /dorm:sig -->

Inherits from `PgdormError` and `RuntimeError`. Raised when an active `tx.stream(...)` iterator is preempted by another statement on the same transaction (query, write, pipeline, savepoint, or second stream) and the caller continues iterating; use a separate connection (such as `pool.stream(...)` alongside writes on `pool`) or keyset pagination (`seek_after(...)`) instead. Leaving the loop early with `break` and then using the transaction does not raise.

### `InFailedSqlTransactionError` {#InFailedSqlTransactionError}

<!-- dorm:sig pgdorm.errors:InFailedSqlTransactionError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `25P02` (`in_failed_sql_transaction`). Raised when further statements are sent on a transaction aborted by an earlier error or an in-flight task cancellation; roll back the transaction or recover via a savepoint.

### `WireTimeoutError` {#WireTimeoutError}

<!-- dorm:sig pgdorm.errors:WireTimeoutError -->
<!-- /dorm:sig -->

Inherits from `PgdormError` and `TimeoutError`. Raised when a PostgreSQL wire round-trip or connect/read deadline expires before the server finishes responding.

### `TransactionTimeoutError` {#TransactionTimeoutError}

<!-- dorm:sig pgdorm.errors:TransactionTimeoutError -->
<!-- /dorm:sig -->

Inherits from `WireTimeoutError` (`PgdormError`, `TimeoutError`). Raised when a client-side `TxOptions(timeout=...)` wall-clock transaction deadline expires before an operation or commit completes; the underlying connection is poisoned and discarded on exit.

### `ConnectionLostError` {#ConnectionLostError}

<!-- dorm:sig pgdorm.errors:ConnectionLostError -->
<!-- /dorm:sig -->

Public base class covering both client-side transport drops (`WireTransportError`, including `OutcomeUnknownError` and `WireTimeoutError`) and server-side shutdowns (`AdminShutdownError`: `57P01`/`57P02`/`57P03`). Catch `OutcomeUnknownError` **before** `ConnectionLostError` and only replay **idempotent** operations automatically.

### `WireTransportError` {#WireTransportError}

<!-- dorm:sig pgdorm.errors:WireTransportError -->
<!-- /dorm:sig -->

Inherits from `ConnectionLostError` and `RuntimeError`. Raised when a TCP/Unix socket drops, TLS negotiation fails, or a DSN cannot connect.

### `PoolTimeoutError` {#PoolTimeoutError}

<!-- dorm:sig pgdorm.errors:PoolTimeoutError -->
<!-- /dorm:sig -->

Inherits from `PgdormError` and `TimeoutError`. Raised when waiting for an available connection exceeds `PoolConfig.acquire_timeout`.

### `OutcomeUnknownError` {#OutcomeUnknownError}

<!-- dorm:sig pgdorm.errors:OutcomeUnknownError -->
<!-- /dorm:sig -->

Inherits from `WireTransportError` (`ConnectionLostError`, `RuntimeError`). Raised when a transport failure occurs after `COMMIT` (or a non-idempotent write) was already transmitted to PostgreSQL so the caller can reconcile state instead of silently replaying the write.

### `OnCommitError` {#OnCommitError}

<!-- dorm:sig pgdorm.errors:OnCommitError -->
<!-- /dorm:sig -->

Inherits from `PgdormError` and `ExceptionGroup[Exception]`. Raised when PostgreSQL has already committed the transaction and one or more registered `tx.on_commit(...)` hooks raised; all remaining hooks still execute and every failure is collected in `.exceptions`.

### `UnknownEnumMemberError` {#UnknownEnumMemberError}

<!-- dorm:sig pgdorm.errors:UnknownEnumMemberError -->
<!-- /dorm:sig -->

Inherits from `PgdormError` and `ValueError`. Raised during hydration when PostgreSQL returns a `TypeTable` or `Enum` member value that the running application version does not declare, naming the table, column, and unknown member value.

### `DeadlockDetectedError` {#DeadlockDetectedError}

<!-- dorm:sig pgdorm.errors:DeadlockDetectedError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `40P01` (`deadlock_detected`). Subclasses `RetryablePgError` and is automatically retried by `Pool.retry_transaction(...)`.

### `SerializationFailureError` {#SerializationFailureError}

<!-- dorm:sig pgdorm.errors:SerializationFailureError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `40001` (`serialization_failure`). Subclasses `RetryablePgError` and is automatically retried by `Pool.retry_transaction(...)`.

### `UndefinedColumnError` {#UndefinedColumnError}

<!-- dorm:sig pgdorm.errors:UndefinedColumnError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `42703` (`undefined_column`). Raised when a statement references a column that does not exist on the target relation.

### `UndefinedTableError` {#UndefinedTableError}

<!-- dorm:sig pgdorm.errors:UndefinedTableError -->
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `42P01` (`undefined_table`). Raised when a statement references a table or relation that does not exist in the active `search_path`.

## Retrying After a Lost Connection

When building a request-level retry loop around PostgreSQL failovers or pool saturation, catch `OutcomeUnknownError` **first** so non-idempotent writes are reconciled instead of blindly replayed:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#retry_connection_lost -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · retry_connection_lost"
async def run_with_reconnect_retry[T](op: Callable[[], Awaitable[T]]) -> T:
    for attempt in range(3):
        try:
            return await op()
        except pgd.errors.OutcomeUnknownError:
            # COMMIT was already on the wire; inspect database state before deciding to retry.
            raise
        except (pgd.errors.ConnectionLostError, pgd.errors.PoolTimeoutError):
            if attempt == 2:
                raise
    raise AssertionError("unreachable")
```
<!-- /dorm:test-code -->

For serialization failures (`40001`) and deadlocks (`40P01`), prefer `pool.retry_transaction(...)`, which retries `pgd.errors.RetryablePgError` with bounded jittered backoff.

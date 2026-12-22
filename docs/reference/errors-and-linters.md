# Errors & Linters

`pgdorm` separates client-side build/lint errors from server-side PostgreSQL protocol errors, mapping PostgreSQL SQLSTATE codes directly onto typed Python exception classes in the Rust wire layer.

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
| `AdminShutdownError` | `PostgresError` | `57P01`, `57P02`, `57P03` | Reconnect / retry |
| `WireTimeoutError` | `PgdormError`, `TimeoutError` | Wire / statement deadline exceeded | Only for read-only / idempotent ops |
| `OutcomeUnknownError` | `PgdormError`, `RuntimeError` | Transport drop after sending `COMMIT` / write | Inspect DB state before retrying |
| `OnCommitError` | `PgdormError`, `ExceptionGroup` | One or more `tx.on_commit(...)` hooks failed after commit | No (DB commit already succeeded) |
| `TooManyRequestsError` | `PgdormError`, `RuntimeError` | Pool wait queue full (`max_waiting`) | Backoff & retry |
| `SubtransactionLimitError` | `PgdormError`, `RuntimeError` | Client/runtime savepoint guard (`max_savepoints`) | No |

---

## Client & Linter Errors

### `PgdormError` {#PgdormError}

<!-- dorm:sig pgdorm:PgdormError -->
```python title="signature"
class PgdormError(Exception): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Base class for all client-side `pgdorm` exceptions (schema linting, query building, join linting, unsafe DML guards, result cardinality, and optimistic locking).

### `SchemaLintError` {#SchemaLintError}

<!-- dorm:sig pgdorm:SchemaLintError -->
```python title="signature"
class SchemaLintError(PgdormError, ValueError): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Raised when a `Table` or `TypeTable` definition violates `pgdorm` schema invariants: explicit table name overrides, missing own-PK (`<table_name>_id`), `TypeTable` naming/code rules, duplicate physical tables/indexes/constraints across a schema set, string discriminators, empty (`""`) or NUL-byte `comment=` strings on tables/columns (PostgreSQL conflates `''` with `NULL`), or referencing a `VIRTUAL` generated column inside a partial `Index(where=...)` or `Exclude(where=...)` predicate (which PostgreSQL rejects at DDL time). See [Column Types & DDL](../story/04_column_types_and_ddl.md).

### `JoinLintError` {#JoinLintError}

<!-- dorm:sig pgdorm:JoinLintError -->
```python title="signature"
class JoinLintError(QueryBuildError): ...
```

Used in: [Ch. 5 — Group Bookings & Folios](../story/05_joins_and_folios.md) · [ASOF & k-NN Joins](../story/field_notes_asof_and_knn_joins.md)
<!-- /dorm:sig -->

Raised during `Select.join(...)` when a join is ambiguous (multiple FKs between tables without an explicit `on=`), violates `require_using=True`, or traverses an unindexed FK without `.allow_seq_scan(reason=...)`. See [Joins & Folios](../story/05_joins_and_folios.md).

### `QueryBuildError` {#QueryBuildError}

<!-- dorm:sig pgdorm:QueryBuildError -->
```python title="signature"
class QueryBuildError(PgdormError, ValueError): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Raised when a query or DML builder is misconfigured (e.g., invalid projection, mismatched set-op arity, invalid `RETURNING` target, or PostgreSQL-illegal row-level locks `.for_update()` / `.for_share()` combined with a scalar `SELECT` without `FROM`, `DISTINCT` / `DISTINCT ON`, `GROUP BY`, `HAVING`, aggregate/window functions, or any `SetOp` combinator such as `UNION` / `INTERSECT` / `EXCEPT`).

### `UnsafeDmlError` {#UnsafeDmlError}

<!-- dorm:sig pgdorm:UnsafeDmlError -->
```python title="signature"
class UnsafeDmlError(QueryBuildError): ...
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Schema Guardrails & UniqueNulls](../story/field_notes_schema_guardrails.md)
<!-- /dorm:sig -->

Raised when compiling or executing an `update(...)` or `delete(...)` without a `.where(...)` clause unless `.allow_full_table(reason=...)` was explicitly declared. See [Patch & Returning](../story/02_patch_and_returning.md).

### `NoResultError` {#NoResultError}

<!-- dorm:sig pgdorm:NoResultError -->
```python title="signature"
class NoResultError(PgdormError, LookupError): ...
```

Used in: [Ch. 18 — The Booking Desk API](../story/18_web_api_and_telemetry.md)
<!-- /dorm:sig -->

Raised by `Pool.one(...)`, `Transaction.one(...)`, and `Pool.json_one(...)` when the query returns zero rows.

### `MultipleResultsError` {#MultipleResultsError}

<!-- dorm:sig pgdorm:MultipleResultsError -->
```python title="signature"
class MultipleResultsError(PgdormError, LookupError): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Raised by `.one(...)`, `.one_or_none(...)`, and `.json_one(...)` when the query returns more than one row.

### `OptimisticLockError` {#OptimisticLockError}

<!-- dorm:sig pgdorm:OptimisticLockError -->
```python title="signature"
class OptimisticLockError(PgdormError, RuntimeError): ...
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Raised by `Pool.update_versioned(...)` (or `Transaction.update_versioned(...)`) when the row's `xmin` or version column no longer matches, indicating a concurrent modification. See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

---

## PostgreSQL Wire & SQLSTATE Errors

### `PostgresError` {#PostgresError}

<!-- dorm:sig pgdorm:PostgresError -->
```python title="signature"
class PostgresError(PgdormError, RuntimeError): ...
```

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md) · [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Base exception for all errors returned by PostgreSQL over the v3 wire protocol, as well as wire-level version and feature gates (connecting to an unsupported PostgreSQL version or executing a feature that requires a newer PostgreSQL major version). For server `ErrorResponse` errors, exposes structured diagnostic fields (`sqlstate`, `message`, `detail`, `hint`, `constraint`, `table`, `column`).

### `IntegrityError` {#IntegrityError}

<!-- dorm:sig pgdorm:IntegrityError -->
```python title="signature"
class IntegrityError(PostgresError): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Base class for PostgreSQL class `23` integrity constraint violations.

### `UniqueViolationError` {#UniqueViolationError}

<!-- dorm:sig pgdorm:UniqueViolationError -->
```python title="signature"
class UniqueViolationError(IntegrityError): ...
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 18 — The Booking Desk API](../story/18_web_api_and_telemetry.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · +1 more
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23505` (`unique_violation`). Raised when an `INSERT`, `UPDATE`, or `MERGE` violates a unique index or primary key constraint.

### `ForeignKeyViolationError` {#ForeignKeyViolationError}

<!-- dorm:sig pgdorm:ForeignKeyViolationError -->
```python title="signature"
class ForeignKeyViolationError(IntegrityError): ...
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · +1 more
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23503` (`foreign_key_violation`). Raised when a referenced parent key does not exist or a referenced row cannot be deleted/updated.

### `NotNullViolationError` {#NotNullViolationError}

<!-- dorm:sig pgdorm:NotNullViolationError -->
```python title="signature"
class NotNullViolationError(IntegrityError): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23502` (`not_null_violation`). Raised when a `NOT NULL` column receives `NULL`.

### `CheckViolationError` {#CheckViolationError}

<!-- dorm:sig pgdorm:CheckViolationError -->
```python title="signature"
class CheckViolationError(IntegrityError): ...
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md)
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23514` (`check_violation`). Raised when a row fails a `CHECK` constraint.

### `ExclusionViolationError` {#ExclusionViolationError}

<!-- dorm:sig pgdorm:ExclusionViolationError -->
```python title="signature"
class ExclusionViolationError(IntegrityError): ...
```

Used in: [Ch. 6 — No Double Bookings](../story/06_temporal_bookings.md) · [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23P01` (`exclusion_violation`). Raised when a row conflicts with an `EXCLUDE` constraint (such as `TemporalUnique` overlapping ranges). See [Temporal Bookings](../story/06_temporal_bookings.md).

### `RestrictViolationError` {#RestrictViolationError}

<!-- dorm:sig pgdorm:RestrictViolationError -->
```python title="signature"
class RestrictViolationError(IntegrityError): ...
```

Used in: [TypeTable vs. ENUM Evolution](../story/field_notes_type_tables_and_enums.md)
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `23001` (`restrict_violation`). Raised when a `RESTRICT` referential action prevents a delete or update.

### `RetryablePgError` {#RetryablePgError}

<!-- dorm:sig pgdorm:RetryablePgError -->
```python title="signature"
class RetryablePgError(PostgresError): ...
```
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `40001` (`serialization_failure`) or `40P01` (`deadlock_detected`). Automatically caught and retried with exponential backoff by `Pool.retry_transaction(...)`. See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

### `LockNotAvailableError` {#LockNotAvailableError}

<!-- dorm:sig pgdorm:LockNotAvailableError -->
```python title="signature"
class LockNotAvailableError(PostgresError): ...
```
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `55P03` (`lock_not_available`). Raised when a `FOR UPDATE NOWAIT` or `lock_timeout` expires before acquiring a lock.

### `QueryCanceledError` {#QueryCanceledError}

<!-- dorm:sig pgdorm:QueryCanceledError -->
```python title="signature"
class QueryCanceledError(PostgresError): ...
```
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `57014` (`query_canceled`). Raised when a statement is canceled by `statement_timeout`, `.timeout(...)`, or `pg_cancel_backend`.

### `ReadOnlyTransactionError` {#ReadOnlyTransactionError}

<!-- dorm:sig pgdorm:ReadOnlyTransactionError -->
```python title="signature"
class ReadOnlyTransactionError(PostgresError): ...
```
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `25006` (`read_only_sql_transaction`). Raised when a write statement executes inside a `READ ONLY` transaction or against a read-only replica.

### `InsufficientPrivilegeError` {#InsufficientPrivilegeError}

<!-- dorm:sig pgdorm:InsufficientPrivilegeError -->
```python title="signature"
class InsufficientPrivilegeError(PostgresError): ...
```
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `42501` (`insufficient_privilege`). Raised when the connected role lacks privileges or fails an RLS policy check. See [Multitenancy & RLS](../story/14_multitenancy_rls.md).

### `DatumVersionMismatchError` {#DatumVersionMismatchError}

<!-- dorm:sig pgdorm:DatumVersionMismatchError -->
```python title="signature"
class DatumVersionMismatchError(RetryablePgError): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `22P07` (`datum_version_mismatch`). Raised when PostgreSQL rejects a serialized datum whose internal format version does not match the server's expected format.

### `AdminShutdownError` {#AdminShutdownError}

<!-- dorm:sig pgdorm:AdminShutdownError -->
```python title="signature"
class AdminShutdownError(PostgresError): ...
```
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `57P01` (`admin_shutdown`), `57P02` (`crash_shutdown`), or `57P03` (`cannot_connect_now`). Indicates server shutdown or restart.

### `TooManyRequestsError` {#TooManyRequestsError}

<!-- dorm:sig pgdorm:TooManyRequestsError -->
```python title="signature"
class TooManyRequestsError(PgdormError, RuntimeError): ...
```
<!-- /dorm:sig -->

Inherits from `PgdormError` and `RuntimeError`. Raised when the connection pool wait queue reaches `max_waiting` and rejects additional waiters (load shedding).

### `SubtransactionLimitError` {#SubtransactionLimitError}

<!-- dorm:sig pgdorm:SubtransactionLimitError -->
```python title="signature"
class SubtransactionLimitError(PgdormError, RuntimeError): ...
```
<!-- /dorm:sig -->

Inherits from `PgdormError` and `RuntimeError`. Raised when a transaction exceeds `max_savepoints` (default `64`), protecting PostgreSQL from subtransaction overflow (`SubtransControlLock` contention).

### `InFailedSqlTransactionError` {#InFailedSqlTransactionError}

<!-- dorm:sig pgdorm:InFailedSqlTransactionError -->
```python title="signature"
class InFailedSqlTransactionError(PostgresError): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

PostgreSQL SQLSTATE `25P02` (`in_failed_sql_transaction`). Raised when further statements are sent on a transaction aborted by an earlier error or an in-flight task cancellation; roll back the transaction or recover via a savepoint.

### `WireTimeoutError` {#WireTimeoutError}

<!-- dorm:sig pgdorm:WireTimeoutError -->
```python title="signature"
class WireTimeoutError(WireTransportError, TimeoutError): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Inherits from `PgdormError` and `TimeoutError`. Raised when a PostgreSQL wire round-trip or connect/read deadline expires before the server finishes responding.

### `OutcomeUnknownError` {#OutcomeUnknownError}

<!-- dorm:sig pgdorm:OutcomeUnknownError -->
```python title="signature"
class OutcomeUnknownError(WireTransportError): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Inherits from `PgdormError` and `RuntimeError`. Raised when a transport failure occurs after `COMMIT` (or a non-idempotent write) was already transmitted to PostgreSQL so the caller can reconcile state instead of silently replaying the write.

### `OnCommitError` {#OnCommitError}

<!-- dorm:sig pgdorm:OnCommitError -->
```python title="signature"
class OnCommitError(PgdormError, ExceptionGroup[Exception]): ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Inherits from `PgdormError` and `ExceptionGroup[Exception]`. Raised when PostgreSQL has already committed the transaction and one or more registered `tx.on_commit(...)` hooks raised; all remaining hooks still execute and every failure is collected in `.exceptions`.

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
| `AdminShutdownError` | `PostgresError` | `57P01`, `57P02`, `57P03` | Reconnect / retry |
| `TooManyRequestsError` | `PostgresError` | `53300` (too many connections) | Backoff & retry |
| `SubtransactionLimitError` | `PostgresError` | Client/runtime savepoint guard (`max_savepoints`) | No |

---

## Client & Linter Errors

### `PgdormError` {#PgdormError}

```python title="signature"
class PgdormError(Exception): ...
```

Base class for all client-side `pgdorm` exceptions (schema linting, query building, join linting, unsafe DML guards, result cardinality, and optimistic locking).

### `SchemaLintError` {#SchemaLintError}

```python title="signature"
class SchemaLintError(PgdormError): ...
```

Raised when a `Table` or `TypeTable` definition violates `pgdorm` schema invariants: explicit table name overrides, missing own-PK (`<table_name>_id`), `TypeTable` naming/code rules, duplicate physical tables/indexes/constraints across a schema set, or string discriminators. See [Column Types & DDL](../story/04_column_types_and_ddl.md).

### `JoinLintError` {#JoinLintError}

```python title="signature"
class JoinLintError(PgdormError): ...
```

Raised during `Select.join(...)` when a join is ambiguous (multiple FKs between tables without an explicit `on=`), violates `require_using=True`, or traverses an unindexed FK without `.allow_seq_scan(reason=...)`. See [Joins & Folios](../story/05_joins_and_folios.md).

### `QueryBuildError` {#QueryBuildError}

```python title="signature"
class QueryBuildError(PgdormError): ...
```

Raised when a query or DML builder is misconfigured (e.g., invalid projection, mismatched set-op arity, invalid `RETURNING` target, or PG 19+ feature requested against a PG 18 server).

### `UnsafeDmlError` {#UnsafeDmlError}

```python title="signature"
class UnsafeDmlError(PgdormError): ...
```

Raised when compiling or executing an `update(...)` or `delete(...)` without a `.where(...)` clause unless `.allow_full_table(reason=...)` was explicitly declared. See [Patch & Returning](../story/02_patch_and_returning.md).

### `NoResultError` {#NoResultError}

```python title="signature"
class NoResultError(PgdormError): ...
```

Raised by `Pool.one(...)`, `Transaction.one(...)`, and `Pool.json_one(...)` when the query returns zero rows.

### `MultipleResultsError` {#MultipleResultsError}

```python title="signature"
class MultipleResultsError(PgdormError): ...
```

Raised by `.one(...)`, `.one_or_none(...)`, and `.json_one(...)` when the query returns more than one row.

### `OptimisticLockError` {#OptimisticLockError}

```python title="signature"
class OptimisticLockError(PgdormError): ...
```

Raised by `Pool.update_versioned(...)` (or `Transaction.update_versioned(...)`) when the row's `xmin` or version column no longer matches, indicating a concurrent modification. See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

---

## PostgreSQL Wire & SQLSTATE Errors

### `PostgresError` {#PostgresError}

```python title="signature"
class PostgresError(Exception):
    sqlstate: str
    message: str
    detail: str | None
    hint: str | None
    constraint: str | None
    table: str | None
    column: str | None
```

Base exception for all errors returned by PostgreSQL over the v3 wire protocol. Exposes structured diagnostic fields (`sqlstate`, `message`, `detail`, `hint`, `constraint`, `table`, `column`) parsed from the `ErrorResponse` message.

### `IntegrityError` {#IntegrityError}

```python title="signature"
class IntegrityError(PostgresError): ...
```

Base class for PostgreSQL class `23` integrity constraint violations.

### `UniqueViolationError` {#UniqueViolationError}

```python title="signature"
class UniqueViolationError(IntegrityError): ...
```

PostgreSQL SQLSTATE `23505` (`unique_violation`). Raised when an `INSERT`, `UPDATE`, or `MERGE` violates a unique index or primary key constraint.

### `ForeignKeyViolationError` {#ForeignKeyViolationError}

```python title="signature"
class ForeignKeyViolationError(IntegrityError): ...
```

PostgreSQL SQLSTATE `23503` (`foreign_key_violation`). Raised when a referenced parent key does not exist or a referenced row cannot be deleted/updated.

### `NotNullViolationError` {#NotNullViolationError}

```python title="signature"
class NotNullViolationError(IntegrityError): ...
```

PostgreSQL SQLSTATE `23502` (`not_null_violation`). Raised when a `NOT NULL` column receives `NULL`.

### `CheckViolationError` {#CheckViolationError}

```python title="signature"
class CheckViolationError(IntegrityError): ...
```

PostgreSQL SQLSTATE `23514` (`check_violation`). Raised when a row fails a `CHECK` constraint.

### `ExclusionViolationError` {#ExclusionViolationError}

```python title="signature"
class ExclusionViolationError(IntegrityError): ...
```

PostgreSQL SQLSTATE `23P01` (`exclusion_violation`). Raised when a row conflicts with an `EXCLUDE` constraint (such as `TemporalPrimaryKey` or `TemporalUnique` overlapping ranges). See [Temporal Bookings](../story/06_temporal_bookings.md).

### `RestrictViolationError` {#RestrictViolationError}

```python title="signature"
class RestrictViolationError(IntegrityError): ...
```

PostgreSQL SQLSTATE `23001` (`restrict_violation`). Raised when a `RESTRICT` referential action prevents a delete or update.

### `RetryablePgError` {#RetryablePgError}

```python title="signature"
class RetryablePgError(PostgresError): ...
```

PostgreSQL SQLSTATE `40001` (`serialization_failure`) or `40P01` (`deadlock_detected`). Automatically caught and retried with exponential backoff by `Pool.retry_transaction(...)`. See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

### `LockNotAvailableError` {#LockNotAvailableError}

```python title="signature"
class LockNotAvailableError(PostgresError): ...
```

PostgreSQL SQLSTATE `55P03` (`lock_not_available`). Raised when a `FOR UPDATE NOWAIT` or `lock_timeout` expires before acquiring a lock.

### `QueryCanceledError` {#QueryCanceledError}

```python title="signature"
class QueryCanceledError(PostgresError): ...
```

PostgreSQL SQLSTATE `57014` (`query_canceled`). Raised when a statement is canceled by `statement_timeout`, `.timeout_ms(...)`, or `pg_cancel_backend`.

### `ReadOnlyTransactionError` {#ReadOnlyTransactionError}

```python title="signature"
class ReadOnlyTransactionError(PostgresError): ...
```

PostgreSQL SQLSTATE `25006` (`read_only_sql_transaction`). Raised when a write statement executes inside a `READ ONLY` transaction or against a read-only replica.

### `InsufficientPrivilegeError` {#InsufficientPrivilegeError}

```python title="signature"
class InsufficientPrivilegeError(PostgresError): ...
```

PostgreSQL SQLSTATE `42501` (`insufficient_privilege`). Raised when the connected role lacks privileges or fails an RLS policy check. See [Multitenancy & RLS](../story/14_multitenancy_rls.md).

### `AdminShutdownError` {#AdminShutdownError}

```python title="signature"
class AdminShutdownError(PostgresError): ...
```

PostgreSQL SQLSTATE `57P01` (`admin_shutdown`), `57P02` (`crash_shutdown`), or `57P03` (`cannot_connect_now`). Indicates server shutdown or restart.

### `TooManyRequestsError` {#TooManyRequestsError}

```python title="signature"
class TooManyRequestsError(PostgresError): ...
```

PostgreSQL SQLSTATE `53300` (`too_many_connections`) or pool admission limit exhaustion (`max_waiting`).

### `SubtransactionLimitError` {#SubtransactionLimitError}

```python title="signature"
class SubtransactionLimitError(PostgresError): ...
```

Raised when a transaction exceeds `max_savepoints` (default `64`), protecting PostgreSQL from subtransaction overflow (`SubtransControlLock` contention).

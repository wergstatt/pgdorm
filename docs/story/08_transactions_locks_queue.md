# Act II · Chapter 8 — Savepoints, `SKIP LOCKED` & `LISTEN/NOTIFY`

Sunday 03:00 AM: three night-shift keepers (Maya, Bruno, and Sofia) are watching the task board while loyalty vouchers are being redeemed concurrently at reception.

Maya needs four battle-tested PostgreSQL concurrency primitives working in harmony:

1. **Advisory locks (`tx.advisory_xact_lock`)** to serialize loyalty adjustments for one guest without locking the whole table.
2. **Savepoints (`tx.savepoint()`)** so an expired bonus voucher rolls back cleanly while preserving the outer transaction.
3. **`pool.retry_transaction(..., isolation="serializable")`** to transparently retry PostgreSQL serialization (`40001`) and deadlock (`40P01`) failures.
4. **`FOR UPDATE SKIP LOCKED` + `LISTEN/NOTIFY`** so PostgreSQL acts as a rock-solid, zero-broker transactional work queue — alerts only fire on `COMMIT` (never on `ROLLBACK`), and concurrent workers never step on each other's rows.

## Savepoints, Advisory Locks & Serializable Retries

{{code: transactions_locks_queue#savepoints_and_advisory_lock}}

## Transactional `LISTEN/NOTIFY` & `SKIP LOCKED` Work Queue

{{code: transactions_locks_queue#claim_next_task}}

{{code: transactions_locks_queue#housekeeping_queue_and_notify}}

!!! warning "PgBouncer transaction pooling"
    `pool.listen(...)` requires a direct session connection (`pool_mode="direct"`). Under `pool_mode="transaction"`, `pgdorm` fails loudly rather than silently dropping notifications.

## Act II Entity-Relationship Diagram

{{erd: act2}}

!!! note "Deep Dive"
    See `tests/sql/listen/README.md` for async `Listener` delivery semantics and PgBouncer guards.

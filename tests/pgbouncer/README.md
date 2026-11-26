# PgBouncer Transaction Pooling & Unnamed-Statement Mode

Transaction-pooler safety (`pool_mode='transaction'`): omits startup `options` (08P01), rejects cross-transaction `on_commit='delete_rows'` staging tables loudly, executes `on_commit='drop'` staging + `MERGE` and RLS `set_config(..., true)` in 1 RTT, and supports `prepared_statements=False` for `max_prepared_statements = 0` proxies.

> Source: [schema.py](./schema.py) · [test_pgbouncer.py](./test_pgbouncer.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `select_by_code`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using ledger_entries_code_key`

```sql
SELECT
  "id",
  "tenant_id",
  "code",
  "amount"
FROM "ledger_entries"
WHERE "code" = $1

/* op:pgbouncer.select_by_code */
```

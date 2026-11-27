# Asynchronous PostgreSQL `LISTEN` / `NOTIFY`

Dedicated PG v3 async `Listener` (`async with pool.listen(...)`) with bounded `recv(timeout=...)`, transactional `tx.notify(...)` ACID delivery (only emitted on `COMMIT`, never on `ROLLBACK`), and loud failure under `pool_mode='transaction'`.

> Source: [schema.py](./schema.py) · [test_listen.py](./test_listen.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `list_event_logs`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using event_log_pkey`

```sql
SELECT "event_log_id", "channel", "payload"
FROM "event_log"
ORDER BY "event_log_id" ASC
/* op:sql.list_event_logs */
```

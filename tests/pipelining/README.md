# Pipelining, Transactions, RLS & O(1) `pg_stat_statements`

Proves `pgdorm`'s signature 1-RTT transactional pipelining (`BEGIN` + RLS `set_config` + parent/child `currval` inserts + `COMMIT` in 1 round-trip), 2-wave Wavefront pipelines, guarded `SAVEPOINT` (PG's 64-SubXact cliff), automatic `40001` retry, and O(1) `pg_stat_statements` cardinality.

> Source: [schema.py](./schema.py) · [test_pipelining.py](./test_pipelining.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `ledger_by_account (auto-FK idx)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Bitmap Heap Scan on ledger_entries → Bitmap Index Scan using idx_ledger_entries_account_id`

```sql
SELECT
  "id",
  "account_id",
  "amount",
  "memo"
FROM "ledger_entries"
WHERE "account_id" = $1

/* op:pipelining.ledger_by_account */
```

### `o1_in_any (1..50 = 1 queryid)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Bitmap Heap Scan on audit_events → Bitmap Index Scan using audit_events_pkey`

```sql
SELECT "id", "entity_code", "action"
FROM "audit_events"
WHERE "id" = ANY($1)

/* op:pipelining.o1_in_any */
```

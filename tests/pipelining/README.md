# Pipelining, Transactions, RLS & O(1) `pg_stat_statements`

Proves `pgdorm`'s signature 1-RTT transactional pipelining (`BEGIN` + RLS `set_config` + parent/child `currval` inserts + `COMMIT` in 1 round-trip), 2-wave Wavefront pipelines, guarded `SAVEPOINT` (PG's 64-SubXact cliff), automatic `40001` retry, and O(1) `pg_stat_statements` cardinality.

> Source: [schema.py](./schema.py) · [test_pipelining.py](./test_pipelining.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `ledger_by_account (auto-FK idx)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Bitmap Heap Scan on ledger_entry → Bitmap Index Scan using idx_ledger_entry_account_id`

```sql
SELECT
  "ledger_entry_id",
  "account_id",
  "amount",
  "memo"
FROM "ledger_entry"
WHERE "account_id" = $1

/* op:pipelining.ledger_by_account */
```

### `o1_in_any (1..50 = 1 queryid)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Bitmap Heap Scan on audit_event → Bitmap Index Scan using audit_event_pkey`

```sql
SELECT "audit_event_id", "entity_code", "action"
FROM "audit_event"
WHERE "audit_event_id" = ANY($1)

/* op:pipelining.o1_in_any */
```

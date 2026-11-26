# Pipelining, Transactions, RLS & O(1) `pg_stat_statements`

Proves `pgdorm`'s signature 1-RTT transactional pipelining (`BEGIN` + RLS `set_config` + parent/child `currval` inserts + `COMMIT` in 1 round-trip), 2-wave Wavefront pipelines, guarded `SAVEPOINT` (PG's 64-SubXact cliff), automatic `40001` retry, and O(1) `pg_stat_statements` cardinality.

> Source: [schema.py](./schema.py) · [test_pipelining.py](./test_pipelining.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries, Round-Trips & PostgreSQL 18 Plans

| Spec | RTTs | Canonical SQL | PG 18 Plan (`enable_seqscan = off`) |
| --- | :---: | --- | --- |
| `ledger_by_account (auto-FK idx)` | **1** | `/* op:pipelining.ledger_by_account */ SELECT "id", "account_id", "amount", "memo" FROM "ledger_entries" WHERE "account_id" = $1` | `Bitmap Heap Scan on ledger_entries -> Bitmap Index Scan using idx_ledger_entries_account_id` |
| `o1_in_any (1..50 = 1 queryid)` | **1** | `/* op:pipelining.o1_in_any */ SELECT "id", "account_id", "amount", "memo" FROM "ledger_entries" WHERE "id" = ANY($1)` | `Bitmap Heap Scan on ledger_entries -> Bitmap Index Scan using ledger_entries_pkey` |

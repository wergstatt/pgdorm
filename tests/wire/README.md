# Wire Protocol Resilience, Pool Hygiene & Ambiguous FK Disambiguation

Battle-tested transport and query-planner invariants: mid-pipeline error recovery on a `max_size=1` pool, duplicate cold statements in a 1-RTT pipeline, transparent `26000`/`0A000` stale-plan recovery, rolled-back `pg_temp` re-creation, `ReadyForQuery` `tx_status` pool hygiene, and `JoinLint` detection + `on=` disambiguation for multi-FK tables.

> Source: [schema.py](./schema.py) · [test_wire.py](./test_wire.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `transfer_sender`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Hash Join → Index Scan using idx_transfer_from_account_id → Hash → Index Scan using account_pkey`

```sql
SELECT "account"."code", "transfer"."amount"
FROM "transfer"
INNER JOIN "account" ON "transfer"."from_account_id" = "account"."account_id"

/* op:wire.transfer_sender */
```

### `transfer_receiver`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Hash Join → Index Scan using idx_transfer_to_account_id → Hash → Index Scan using account_pkey`

```sql
SELECT "account"."code", "transfer"."amount"
FROM "transfer"
INNER JOIN "account" ON "transfer"."to_account_id" = "account"."account_id"

/* op:wire.transfer_receiver */
```

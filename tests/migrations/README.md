# PostgreSQL 18+ Self-Hosted `_pgdorm` Migrations

Pure-Python, functional data-oriented migration engine self-hosted in `_pgdorm` using top-level `pg.Table`/`pg.TypeTable` models, read-only `pg_catalog` ORM models, 1-RTT PG 18 catalog introspection, 3-way drift detection, PG 18 online `NOT NULL NOT VALID` / `CONCURRENTLY` DDL, and a zero-dependency stdlib CLI.

> Source: [schema.py](./schema.py) · [test_migrations.py](./test_migrations.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `v2 Joined Query After Online Migration`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Sort → Nested Loop → Index Only Scan using account_pkey → Bitmap Heap Scan on customer_order → Bitmap Index Scan using idx_customer_order_account_id`

```sql
SELECT
  "customer_order"."customer_order_id",
  "customer_order"."account_id",
  "customer_order"."order_status_id",
  "customer_order"."amount",
  "customer_order"."tax",
  "customer_order"."note"
FROM "customer_order"
INNER JOIN "account" USING ("account_id")
ORDER BY "customer_order"."customer_order_id" ASC
```

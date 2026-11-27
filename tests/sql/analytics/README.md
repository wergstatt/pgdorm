# Advanced SQL: Aliases, ROLLUP, Windows (`QUALIFY`), Keyset & `FOR UPDATE`

100%-PostgreSQL analytical & transactional query primitives: typed `Table.alias(...)` self-joins with `JoinLint`, `GROUP BY ROLLUP`/`CUBE` + `FILTER (WHERE ...)`, window functions with `.qualify(...)` subquery wrapping and PG 19 `IGNORE NULLS` capability gating, row-value tuple keyset pagination `(a, b) > ($1, $2)`, and `FOR UPDATE SKIP LOCKED` concurrency.

> Source: [schema.py](./schema.py) · [test_analytics.py](./test_analytics.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `employee_managers_self_join`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Sort → Hash Join → Index Scan using employee_pkey → Hash → Index Scan using employee_pkey`

```sql
SELECT "employee"."name", "mgr"."name"
FROM "employee"
LEFT JOIN "employee" AS "mgr" ON "employee"."manager_id" = "mgr"."employee_id"
ORDER BY "employee"."employee_id" ASC
/* op:sql.employee_managers */
```

### `top_sale_per_region_qualify`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Subquery Scan → WindowAgg → WindowAgg → Sort → Seq Scan on sale`

```sql
SELECT *
FROM (
SELECT
  "region",
  "amount",
  ROW_NUMBER() OVER (PARTITION BY "region" ORDER BY "amount" DESC, "sale_id" ASC) AS "rn",
  SUM("amount") OVER (PARTITION BY "region" ORDER BY "amount" DESC, "sale_id" ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS "running_total"
FROM "sale"
) AS "_q"
WHERE "rn" = $1
ORDER BY "region" ASC
/* op:sql.top_sale_per_region */
```

### `claim_sale_skip_locked`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Limit → LockRows → Index Scan using sale_pkey`

```sql
SELECT
  "sale_id",
  "employee_id",
  "region",
  "channel",
  "amount",
  "bonus",
  "paid"
FROM "sale"
WHERE "paid" = $1
ORDER BY "sale_id" ASC
LIMIT $2
FOR UPDATE SKIP LOCKED
/* op:sql.claim_sale */
```

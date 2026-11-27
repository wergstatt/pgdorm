# Declarative PostgreSQL Partitioning (`PARTITION BY RANGE`) & Pruning

Declares a `PARTITION BY RANGE (occurred_at)` table, creates monthly child partitions via `db.create_partition(...)`, and proves PostgreSQL 18 partition pruning eliminates untouched months directly in `EXPLAIN (FORMAT JSON)`.

> Source: [schema.py](./schema.py) · [test_partitioning.py](./test_partitioning.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `jan_metrics (prunes Feb)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Bitmap Heap Scan on metric_event_2026_01 → Bitmap Index Scan using metric_event_2026_01_pkey`

```sql
SELECT
  "metric_event_id",
  "occurred_at",
  "service",
  "latency_ms"
FROM "metric_event"
WHERE "occurred_at" >= $1 AND "occurred_at" < $2

/* op:partitioning.jan_metrics */
```

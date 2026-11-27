# Zero-Copy Arrow C Stream (`__arrow_c_stream__`) & `COPY BINARY`

Bidirectional columnar I/O backed by Apache Arrow Rust FFI (`Utf8View`, `Decimal128`, `Timestamp(us, UTC)`, jagged `List[str]`): `db.arrow(stmt)` decodes binary `DataRow` frames directly into an `ArrowStream` PyCapsule for Polars/PyArrow/DuckDB; `db.copy_to_arrow(...)` streams chunked `COPY TO STDOUT (FORMAT binary)`; `db.copy_from_arrow(...)` streams any `__arrow_c_stream__` producer directly into `COPY FROM STDIN (FORMAT binary)` with PG 19 `on_error='set_null'` capability gating.

> Source: [schema.py](./schema.py) · [test_arrow.py](./test_arrow.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `select_api_metrics_arrow`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using metric_pkey`

```sql
SELECT
  "metric_id",
  "service",
  "code",
  "active",
  "value",
  "amount",
  "note",
  "tags",
  "recorded_at"
FROM "metric"
WHERE "service" = $1
ORDER BY "metric_id" ASC
/* op:arrow.select_api_metrics */
```

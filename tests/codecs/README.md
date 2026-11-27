# Binary Wire Codec Boundaries & Edge Cases

Battle-tested PostgreSQL v3 binary protocol round-trips covering INT4/INT8 min/max, FLOAT8 -0.0/±Inf/NaN, extreme NUMERIC weights & Infinity/NaN rejection, pre-1970 and non-UTC TIMESTAMPTZ, nullable/empty arrays, discrete/unbounded/empty ranges, JSONB, and SQL-injection parameter binding.

> Source: [schema.py](./schema.py) · [test_codecs.py](./test_codecs.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `empty_any_array`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using codec_row_pkey`

```sql
SELECT
  "codec_row_id",
  "i2",
  "i4",
  "i8",
  "f8",
  "num",
  "txt",
  "raw",
  "ts",
  "payload",
  "tags",
  "int_span",
  "ts_span"
FROM "codec_row"
WHERE "codec_row_id" = ANY($1)
/* op:codecs.empty_any_array */
```

### `sqli_bound_where`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Seq Scan on codec_row`

```sql
SELECT
  "codec_row_id",
  "i2",
  "i4",
  "i8",
  "f8",
  "num",
  "txt",
  "raw",
  "ts",
  "payload",
  "tags",
  "int_span",
  "ts_span"
FROM "codec_row"
WHERE "txt" = $1
/* op:codecs.sqli_bound_where */
```

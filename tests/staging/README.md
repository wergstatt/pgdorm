# Staging `pg_temp` Tables & PostgreSQL 18 `MERGE ... RETURNING`

Demonstrates zero-catalog-churn `pg_temp` tables (`ON COMMIT DELETE ROWS` reused per physical connection with skipped DDL on warm calls), `ON COMMIT DROP`, dynamic staging indexes + `ANALYZE`, and 1-RTT fused `stage` + PG 18 `MERGE ... RETURNING merge_action(), OLD.*, NEW.*`.

> Source: [schema.py](./schema.py) · [test_staging.py](./test_staging.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `upsert_products (1-RTT warm stage + MERGE + COMMIT)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Merge on product (using pg_temp.stage_product + product_sku_key)`

```sql
MERGE INTO "product" AS t
USING "pg_temp"."stage_product" AS s
ON t."sku" = s."sku"
WHEN MATCHED THEN
  UPDATE SET
    "name" = s."name",
    "price" = s."price"
WHEN NOT MATCHED THEN
  INSERT ("sku", "name", "price")
  VALUES (s."sku", s."name", s."price")
RETURNING merge_action(), t."sku", OLD."price", NEW."price"

/* op:staging.upsert_products */
```

### `product_by_sku`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using product_sku_key`

```sql
SELECT
  "product_id",
  "sku",
  "name",
  "price"
FROM "product"
WHERE "sku" = $1

/* op:staging.product_by_sku */
```

# Zero-Dependency Pydantic v2 Protocol & Illustrative FastAPI App

`pg.Table`, `pg.Range[T]`, `pg.Create[T]`, and 3-state `pg.Patch[T]` implement Pydantic v2's lazy `__get_pydantic_core_schema__` protocol with **zero runtime dependencies** (`dependencies = []`) and **zero FastAPI-specific code**. DB hydration remains slotted (~200 B/row, never inheriting `BaseModel`), while FastAPI, Litestar, FastMCP, and OpenAPI validate JSON, serialize models, and enforce `MaxLen`, `Numeric`, `server_managed`, and 3-state `PATCH` semantics (`UNSET` vs `None` vs falsy `0`/`False`/`""`).

> Source: [schema.py](./schema.py) · [test_web.py](./test_web.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `patch_invoice_3state`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `ModifyTable on invoice → Index Scan using invoice_pkey`

```sql
UPDATE "invoice"
SET
  "amount" = $1,
  "discount" = $2,
  "note" = $3
WHERE "invoice_id" = $4
RETURNING "invoice_id", "code", "status", "amount", "discount", "tax_exempt", "note", "billing_window", "meta", "created_at", "net_amount"
/* op:web.patch_invoice */
```

### `get_invoice_by_pk`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using invoice_pkey`

```sql
SELECT
  "invoice_id",
  "code",
  "status",
  "amount",
  "discount",
  "tax_exempt",
  "note",
  "billing_window",
  "meta",
  "created_at",
  "net_amount"
FROM "invoice"
WHERE "invoice_id" = $1
/* op:web.get_invoice */
```

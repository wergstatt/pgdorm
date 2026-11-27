# PostgreSQL 18 — `uuidv7()`, `VIRTUAL` Columns, `RETURNING OLD/NEW` & Temporal

Exercises PostgreSQL 18 native features: server & client monotonic `uuidv7()`, zero-storage `VIRTUAL` generated columns, `RETURNING OLD` / `NEW` deltas, `TSTZRANGE` binary codecs, and `PRIMARY KEY (room_id, during WITHOUT OVERLAPS)`.

> Source: [schema.py](./schema.py) · [test_pg18.py](./test_pg18.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `update_order_returning_old_new`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `ModifyTable on order → Index Scan using order_pkey`

```sql
UPDATE "order"
SET "subtotal" = $1
WHERE "order_id" = $2
RETURNING OLD."total", NEW."total"

/* op:pg18.update_order_returning_old_new */
```

### `find_overlapping_reservations`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using reservation_pkey`

```sql
SELECT "room_id", "during", "guest"
FROM "reservation"
WHERE "room_id" = $1 AND "during" && $2

/* op:pg18.find_overlapping_reservations */
```

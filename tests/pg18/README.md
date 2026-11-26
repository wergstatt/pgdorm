# PostgreSQL 18 — `uuidv7()`, `VIRTUAL` Columns, `RETURNING OLD/NEW` & Temporal

Exercises PostgreSQL 18 native features: server & client monotonic `uuidv7()`, zero-storage `VIRTUAL` generated columns, `RETURNING OLD` / `NEW` deltas, `TSTZRANGE` binary codecs, and `PRIMARY KEY (room_id, during WITHOUT OVERLAPS)`.

> Source: [schema.py](./schema.py) · [test_pg18.py](./test_pg18.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries, Round-Trips & PostgreSQL 18 Plans

| Spec | RTTs | Canonical SQL | PG 18 Plan (`enable_seqscan = off`) |
| --- | :---: | --- | --- |
| `update_order_returning_old_new` | **1** | `/* op:pg18.update_order_returning_old_new */ UPDATE "orders" SET "subtotal" = $1 WHERE "id" = $2 RETURNING OLD."total", NEW."total"` | `ModifyTable on orders -> Index Scan using orders_pkey` |
| `find_overlapping_reservations` | **1** | `/* op:pg18.find_overlapping_reservations */ SELECT "room_id", "during", "guest" FROM "reservations" WHERE "room_id" = $1 AND "during" && $2` | `Index Scan using reservations_pkey` |

# Discriminated Single-Table Inheritance (STI) with `TypeTable` & Auto-`CHECK`

Maps a discriminated sum type (`Payment` -> `CardPayment` | `WirePayment`) onto a `PaymentType` integer lookup table (`pg.TypeTable`, never string discriminators) with strict disjoint auto-`CHECK` constraints, polymorphic `IntEnum` hydration, and auto-scoped variant queries.

> Source: [schema.py](./schema.py) · [test_inheritance.py](./test_inheritance.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `get_payment (polymorphic)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using payment_pkey`

```sql
SELECT
  "payment_id",
  "payment_type_id",
  "amount",
  "card_last4",
  "iban"
FROM "payment"
WHERE "payment_id" = $1
/* op:inheritance.get_payment */
```

### `card_payments (auto-scoped)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Scoped by payment_type_id = $1 (INT4)`

```sql
SELECT
  "payment_id",
  "payment_type_id",
  "amount",
  "card_last4"
FROM "payment"
WHERE "payment_type_id" = $1
/* op:inheritance.card_payments */
```

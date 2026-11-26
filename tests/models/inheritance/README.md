# Discriminated Single-Table Inheritance (STI) with Auto-`CHECK`

Maps a discriminated sum type (`Payment` -> `CardPayment` | `WirePayment`) onto one PostgreSQL table with auto-generated `CHECK` constraints enforcing variant NOT NULL invariants, polymorphic hydration, and auto-scoped variant queries.

> Source: [schema.py](./schema.py) · [test_inheritance.py](./test_inheritance.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `get_payment (polymorphic)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using payments_pkey`

```sql
SELECT
  "payment_id",
  "kind",
  "amount",
  "card_last4",
  "iban"
FROM "payments"
WHERE "payment_id" = $1

/* op:inheritance.get_payment */
```

### `card_payments (auto-scoped)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Scoped by kind = $1`

```sql
SELECT
  "payment_id",
  "kind",
  "amount",
  "card_last4"
FROM "payments"
WHERE "kind" = $1

/* op:inheritance.card_payments */
```

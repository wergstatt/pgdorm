# Read-Only Pool & Transaction Capabilities

Static `ty` + runtime PostgreSQL `BEGIN READ ONLY` capability separation via `pg.ReadPool` and `pg.ReadTransaction`.

> Source: [schema.py](./schema.py) · [test_readonly.py](./test_readonly.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `1-RTT ReadPool Query`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using ledger_item_pkey`

```sql
SELECT "ledger_item_id", "label", "amount"
FROM "ledger_item"
ORDER BY "ledger_item_id" ASC
/* op:ro.list */
```

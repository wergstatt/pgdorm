# Composite Foreign Keys, PG 15 `SET NULL (col)`, `USING` Joins & `JoinLint`

Multi-tenant composite PKs/FKs demonstrating PG 15 column-targeted `ON DELETE SET NULL (assignee_id)`, automatic `JOIN ... USING (...)` for symmetric natural/composite keys, `ON` fallback for role-named FKs, and compile-time `JoinLint` rejecting unindexed joins unless explicitly acknowledged.

> Source: [schema.py](./schema.py) · [test_composite.py](./test_composite.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `order_lines_using`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Sort → Nested Loop → Bitmap Heap Scan on orders → Bitmap Index Scan using orders_pkey → Materialize → Bitmap Heap Scan on order_items → Bitmap Index Scan using order_items_pkey`

```sql
SELECT
  "orders"."order_id",
  "orders"."status",
  "order_items"."sku",
  "order_items"."amount"
FROM "orders"
INNER JOIN "order_items" USING ("tenant_id", "order_id")
WHERE "orders"."tenant_id" = $1
ORDER BY "order_items"."line_no" ASC

/* op:composite.order_lines_using */
```

### `tasks_with_assignee`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Hash Join → Bitmap Heap Scan on tasks → Bitmap Index Scan using idx_tasks_tenant_id_assignee_id → Hash → Bitmap Heap Scan on members → Bitmap Index Scan using members_pkey`

```sql
SELECT "tasks"."title", "members"."name"
FROM "tasks"
LEFT JOIN "members" ON "tasks"."tenant_id" = "members"."tenant_id" AND "tasks"."assignee_id" = "members"."user_id"
WHERE "tasks"."tenant_id" = $1

/* op:composite.tasks_with_assignee */
```

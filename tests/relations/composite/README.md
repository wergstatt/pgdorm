# Composite Foreign Keys, PG 15 `SET NULL (col)`, `USING` Joins & `JoinLint`

Every table owns its own `<table_name>_id` PK while composite `UNIQUE` constraints back multi-tenant composite FKs, PG 15 column-targeted `ON DELETE SET NULL (assignee_id)`, automatic `JOIN ... USING (...)`, `ON` fallback for role-named FKs, and compile-time `JoinLint`.

> Source: [schema.py](./schema.py) · [test_composite.py](./test_composite.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `order_lines_using`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Sort → Nested Loop → Bitmap Heap Scan on order → Bitmap Index Scan using order_tenant_id_order_id_key → Materialize → Bitmap Heap Scan on order_item → Bitmap Index Scan using order_item_tenant_id_order_id_line_no_key`

```sql
SELECT
  "order"."order_id",
  "order"."status",
  "order_item"."sku",
  "order_item"."amount"
FROM "order"
INNER JOIN "order_item" USING ("tenant_id", "order_id")
WHERE "order"."tenant_id" = $1
ORDER BY "order_item"."line_no" ASC

/* op:composite.order_lines_using */
```

### `tasks_with_assignee`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Hash Join → Bitmap Heap Scan on task → Bitmap Index Scan using idx_task_tenant_id_assignee_id → Hash → Bitmap Heap Scan on member → Bitmap Index Scan using member_tenant_id_member_id_key`

```sql
SELECT "task"."title", "member"."name"
FROM "task"
LEFT JOIN "member" ON "task"."tenant_id" = "member"."tenant_id" AND "task"."assignee_id" = "member"."member_id"
WHERE "task"."tenant_id" = $1

/* op:composite.tasks_with_assignee */
```

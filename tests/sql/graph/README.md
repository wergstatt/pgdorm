# CTEs (`WITH RECURSIVE`), Set Ops, Chunked `LATERAL` JSONB & `SplitQuery`

Graph and multi-collection query primitives: SELECT-only `pg.cte()` / `pg.recursive_cte()` with PG 14 `SEARCH` & `CYCLE`, set operations (`union_all`, `intersect`, `except_`) with automatic parameter renumbering, `LATERAL` JSONB aggregation chunked at 50 fields (`||`) to bypass PG's 100-argument `FUNC_MAX_ARGS` limit, and snapshot-consistent 2-RTT `SplitQuery` under `REPEATABLE READ READ ONLY`.

> Source: [schema.py](./schema.py) · [test_graph.py](./test_graph.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `org_tree_recursive`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Sort → Recursive Union → Seq Scan on org_node → Hash Join → Bitmap Heap Scan on org_node → Bitmap Index Scan using idx_org_node_parent_id → Hash → WorkTable Scan → CTE Scan`

```sql
WITH RECURSIVE "org_tree" ("org_node_id", "name", "parent_id") AS (
SELECT "org_node_id", "name", "parent_id"
FROM "org_node"
WHERE "parent_id" IS NULL
UNION ALL
SELECT "org_node"."org_node_id", "org_node"."name", "org_node"."parent_id"
FROM "org_node"
INNER JOIN "org_tree" ON "org_node"."parent_id" = "org_tree"."org_node_id"
)
SEARCH DEPTH FIRST BY "org_node_id" SET "order_col"
CYCLE "org_node_id" SET "is_cycle" USING "path"
SELECT "name", "is_cycle"
FROM "org_tree"
ORDER BY "order_col" ASC
/* op:sql.org_tree_recursive */
```

### `lateral_chunked_jsonb`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Sort → Nested Loop → Bitmap Heap Scan on org_node → Bitmap Index Scan using idx_org_node_parent_id → Aggregate → Sort → Bitmap Heap Scan on project → Bitmap Index Scan using idx_project_org_node_id`

```sql
WITH "_p" AS NOT MATERIALIZED (
SELECT "name", "org_node_id"
FROM "org_node"
WHERE "parent_id" = $1
)
SELECT "_p"."name", "_lat"."projects_json"
FROM "_p"
LEFT JOIN LATERAL (
  SELECT COALESCE(jsonb_agg(jsonb_build_object('title', "_c"."title", 'k0', "_c"."title", 'k1', "_c"."title", 'k2', "_c"."title", 'k3', "_c"."title", 'k4', "_c"."title", 'k5', "_c"."title", 'k6', "_c"."title", 'k7', "_c"."title", 'k8', "_c"."title", 'k9', "_c"."title", 'k10', "_c"."title", 'k11', "_c"."title", 'k12', "_c"."title", 'k13', "_c"."title", 'k14', "_c"."title", 'k15', "_c"."title", 'k16', "_c"."title", 'k17', "_c"."title", 'k18', "_c"."title", 'k19', "_c"."title", 'k20', "_c"."title", 'k21', "_c"."title", 'k22', "_c"."title", 'k23', "_c"."title", 'k24', "_c"."title", 'k25', "_c"."title", 'k26', "_c"."title", 'k27', "_c"."title", 'k28', "_c"."title", 'k29', "_c"."title", 'k30', "_c"."title", 'k31', "_c"."title", 'k32', "_c"."title", 'k33', "_c"."title", 'k34', "_c"."title", 'k35', "_c"."title", 'k36', "_c"."title", 'k37', "_c"."title", 'k38', "_c"."title", 'k39', "_c"."title", 'k40', "_c"."title", 'k41', "_c"."title", 'k42', "_c"."title", 'k43', "_c"."title", 'k44', "_c"."title", 'k45', "_c"."title", 'k46', "_c"."title", 'k47', "_c"."title", 'k48', "_c"."title") || jsonb_build_object('k49', "_c"."title", 'k50', "_c"."title", 'k51', "_c"."title", 'k52', "_c"."title", 'k53', "_c"."title", 'k54', "_c"."title", 'k55', "_c"."title", 'k56', "_c"."title", 'k57', "_c"."title", 'k58', "_c"."title") ORDER BY "_c"."project_id" ASC), '[]'::jsonb) AS "projects_json"
  FROM "project" AS "_c"
  WHERE "_c"."org_node_id" = "_p"."org_node_id"
) AS "_lat" ON TRUE
ORDER BY "_p"."org_node_id" ASC
/* op:sql.lateral_chunked_jsonb */
```

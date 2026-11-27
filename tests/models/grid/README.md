# Class-Table Inheritance (CTI) — Electrical Grid Graph (`Vertex` & `Edge`)

Demonstrates normalized Class-Table Inheritance (`joined=True`) on an electrical grid graph: open overlapping `Vertex` subtypes (`Substation`, `Generator`) and strictly disjoint `EdgeType`-discriminated `Edge` subtypes (`PowerLine`, `Transformer`) enforced purely by PostgreSQL `UNIQUE` + `CHECK` + composite FK (zero triggers), with 1-RTT writable-CTE inserts and auto-`JOIN ... USING`.

> Source: [schema.py](./schema.py) · [test_grid.py](./test_grid.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `hv_substations (auto-USING CTI)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Sort → Merge Join → Index Scan using substation_pkey → Index Scan using vertex_pkey`

```sql
/* op:grid.hv_substations */
SELECT
  "substation"."vertex_id",
  "vertex"."code",
  "vertex"."nominal_kv",
  "substation"."bay_count"
FROM "substation"
INNER JOIN "vertex" USING ("vertex_id")
WHERE "vertex"."nominal_kv" >= $1 AND "substation"."bay_count" >= $2
ORDER BY "vertex"."code" ASC
```

### `line_with_origin_vertex (graph join)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Nested Loop → Nested Loop → Index Scan using power_line_pkey → Index Scan using edge_edge_id_edge_type_id_key → Index Scan using vertex_pkey`

```sql
/* op:grid.line_with_origin_vertex */
SELECT
  "edge"."name",
  "power_line"."length_km",
  "vertex"."code",
  "vertex"."nominal_kv"
FROM "power_line"
INNER JOIN "edge" USING ("edge_id")
INNER JOIN "vertex" ON "edge"."from_vertex_id" = "vertex"."vertex_id"
WHERE "power_line"."edge_id" = $1
```

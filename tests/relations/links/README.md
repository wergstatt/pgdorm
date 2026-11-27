# Ternary Link Tables, Leftmost-Prefix FK Dedup & Chained `USING` Joins

Models a multi-tenant ternary membership table (`Member x Project x Role`) with its own `project_membership_id` PK, a 4-column `UNIQUE` constraint deduplicating the leading FK index, and strict chained `INNER JOIN ... USING (...)`.

> Source: [schema.py](./schema.py) · [test_links.py](./test_links.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `project_roster (4-table USING)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Nested Loop → Nested Loop → Nested Loop → Index Only Scan using project_membership_tenant_id_member_id_project_id_role_id_key → Index Scan using member_tenant_id_member_id_key → Index Scan using project_tenant_id_project_id_key → Index Scan using role_tenant_id_role_id_key`

```sql
SELECT "project"."slug", "member"."email", "role"."name"
FROM "project_membership"
INNER JOIN "member" USING ("tenant_id", "member_id")
INNER JOIN "project" USING ("tenant_id", "project_id")
INNER JOIN "role" USING ("tenant_id", "role_id")
WHERE "project_membership"."tenant_id" = $1 AND "project_membership"."project_id" = $2
ORDER BY "member"."member_id" ASC

/* op:links.project_roster */
```

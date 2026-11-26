# Ternary Link Tables, Leftmost-Prefix FK Dedup & Chained `USING` Joins

Models a multi-tenant ternary membership table (`Member x Project x Role`) with 4-column composite PK, automatic leftmost-prefix FK index deduplication, and strict chained `INNER JOIN ... USING (...)` across all four tables.

> Source: [schema.py](./schema.py) · [test_links.py](./test_links.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `project_roster (4-table USING)`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Nested Loop → Nested Loop → Nested Loop → Index Only Scan using project_memberships_pkey → Index Scan using members_pkey → Index Scan using projects_pkey → Index Scan using roles_pkey`

```sql
SELECT "projects"."slug", "members"."email", "roles"."name"
FROM "project_memberships"
INNER JOIN "members" USING ("tenant_id", "user_id")
INNER JOIN "projects" USING ("tenant_id", "project_id")
INNER JOIN "roles" USING ("tenant_id", "role_id")
WHERE "project_memberships"."tenant_id" = $1 AND "project_memberships"."project_id" = $2
ORDER BY "members"."user_id" ASC

/* op:links.project_roster */
```

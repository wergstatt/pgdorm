# Quickstart — Pure Python Types, Binary Wire, `UNNEST` & 1-RTT Pipelining

Defines `User` and `Post` with standard Python types (`str`, `int`, `UUID`, `Decimal`, `list[str]`, `datetime`), automatic FK indexing (`idx_post_author_id`), ordered `UNNEST` bulk inserts, `= ANY($1)` predicates, and 1-RTT pipelining.

> Source: [schema.py](./schema.py) · [test_quickstart.py](./test_quickstart.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `posts_by_author`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Sort → Bitmap Heap Scan on post → Bitmap Index Scan using idx_post_author_id`

```sql
SELECT
  "post_id",
  "author_id",
  "title",
  "published",
  "views"
FROM "post"
WHERE "author_id" = $1
ORDER BY "views" DESC

/* op:quickstart.posts_by_author */
```

### `posts_by_ids`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Bitmap Heap Scan on post → Bitmap Index Scan using post_pkey`

```sql
SELECT
  "post_id",
  "author_id",
  "title",
  "published",
  "views"
FROM "post"
WHERE "post_id" = ANY($1)

/* op:quickstart.posts_by_ids */
```

### `bulk_insert_posts`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `ModifyTable on post → Subquery Scan → Function Scan`

```sql
INSERT INTO "post" ("author_id", "title", "published", "views")
SELECT u.c0, u.c1, u.c2, u.c3
FROM unnest($1, $2, $3, $4) WITH ORDINALITY AS u(c0, c1, c2, c3, ord)
ORDER BY u.ord
RETURNING "post_id", "author_id", "title", "published", "views"

/* op:quickstart.bulk_insert_posts */
```

# Quickstart — Pure Python Types, Binary Wire, `UNNEST` & 1-RTT Pipelining

Defines `User` and `Post` with standard Python types (`str`, `int`, `UUID`, `Decimal`, `list[str]`, `datetime`), automatic FK indexing (`idx_posts_author_id`), ordered `UNNEST` bulk inserts, `= ANY($1)` predicates, and 1-RTT pipelining.

> Source: [schema.py](./schema.py) · [test_quickstart.py](./test_quickstart.py)

## Schema

```mermaid
erDiagram
    users {
        BIGINT id PK
        UUID external_id UK
        TEXT email UK
        VARCHAR_80 display_name
        TEXT_ARRAY tags
        NUMERIC_12_2 balance
        TEXT bio
        TIMESTAMPTZ created_at
    }
    posts {
        BIGINT id PK
        BIGINT author_id FK
        TEXT title
        BOOLEAN published
        INTEGER views
    }
    users ||--o{ posts : "author_id"
```

## Verified Queries, Round-Trips & PostgreSQL 18 Plans

| Spec | RTTs | Canonical SQL | PG 18 Plan (`enable_seqscan = off`) |
| --- | :---: | --- | --- |
| `posts_by_author` | **1** | `/* op:quickstart.posts_by_author */ SELECT "id", "author_id", "title", "published", "views" FROM "posts" WHERE "author_id" = $1 ORDER BY "views" DESC` | `Sort -> Bitmap Heap Scan on posts -> Bitmap Index Scan using idx_posts_author_id` |
| `posts_by_ids` | **1** | `/* op:quickstart.posts_by_ids */ SELECT "id", "author_id", "title", "published", "views" FROM "posts" WHERE "id" = ANY($1)` | `Bitmap Heap Scan on posts -> Bitmap Index Scan using posts_pkey` |
| `bulk_insert_posts` | **1** | `/* op:quickstart.bulk_insert_posts */ INSERT INTO "posts" ("author_id", "title", "published", "views") SELECT u.c0, u.c1, u.c2, u.c3 FROM unnest($1, $2, $3, $4) WITH ORDINALITY AS u(c0, c1, c2, c3, ord) ORDER BY u.ord RETURNING "id", "author_id", "title", "published", "views"` | `ModifyTable on posts -> Subquery Scan -> Function Scan` |

# Abstract Mixins, Typed `Jsonb[T]` & PG 18 Virtual Projections

Combines slot-safe `abstract=True` mixins (`TenantScoped`, `Timestamped`) with binary `JSONB` (`pg.Jsonb[dict[str, Any]]`) and a zero-storage PG 18 `VIRTUAL` generated column projecting `meta->>'region'`.

> Source: [schema.py](./schema.py) · [test_mixins.py](./test_mixins.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `get_article`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using articles_pkey`

```sql
SELECT
  "created_at",
  "tenant_id",
  "article_id",
  "title",
  "meta",
  "region"
FROM "articles"
WHERE "article_id" = $1

/* op:mixins.get_article */
```

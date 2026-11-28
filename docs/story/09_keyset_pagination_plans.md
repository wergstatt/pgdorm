# Act III · Chapter 9 — Keyset Pagination & `LATERAL` JSONB

Month 2: word has spread across the savanna, and The Elephant Dormitory's guest directory has grown to thousands of elephants. Receptionists scrolling deep into the directory complain that `OFFSET 5000 LIMIT 50` crawls — and worse, when a new elephant checks in mid-scroll, guests jump between pages.

## Row-Value Keyset Pagination (`pg.tuple_`)

Instead of counting and discarding thousands of rows with `OFFSET`, Maya indexes `(last_name, guest_id)` (`idx_guest_directory` in `examples/schema.py`) and passes the last seen row as a **row-value cursor**:

```sql
WHERE ("last_name", "guest_id") > ($1, $2)
ORDER BY "last_name" ASC, "guest_id" ASC
LIMIT 2
```

Every page shares **one constant SQL shape**, executes in $O(\log N)$ time directly against `idx_guest_directory` (verified live with `plan.assert_uses_index("idx_guest_directory")`), and never skips or duplicates rows during concurrent inserts.

{{code: keyset_pagination_plans#paginate_guest_directory}}

## Nesting Children in PostgreSQL with `pg.lateral_jsonb`

When reception needs a dormitory card with its embedded room list in one query (without a Cartesian join), `pg.lateral_jsonb(...)` pushes JSON array aggregation straight into PostgreSQL's `LATERAL` subquery — automatically chunking object builders at 50 fields (`||`) to stay clear of PostgreSQL's 100-argument `FUNC_MAX_ARGS` limit:

{{code: keyset_pagination_plans#nested_rooms_with_lateral_jsonb}}

!!! note "Deep Dive"
    See `tests/sql/analytics/README.md` (keyset pagination plans) and `tests/sql/graph/README.md` (60-field chunked `lateral_jsonb`).

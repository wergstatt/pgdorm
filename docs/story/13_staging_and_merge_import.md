# Act IV · Chapter 13 — Nightly Feeds (`pg_temp` Staging & `MERGE`)

Every midnight, external travel agencies drop a bulk guest-update feed onto the Lisbon server. Some elephants are already registered (needing surname or country refreshes), while others are brand-new arrivals.

Instead of firing hundreds of individual `SELECT` + `INSERT`/`UPDATE` statements, Maya stages the entire feed into a transaction-scoped **`pg_temp` table (`on_commit="drop"`, PgBouncer-safe)** and merges it into `guest` using PostgreSQL 18's **`MERGE ... RETURNING merge_action(), OLD, NEW`** — all fused into **1 single round trip**.

## Ephemeral Staging Table & 1-RTT `MERGE`

- `temp=True, on_commit="drop"` works cleanly behind both direct pools and PgBouncer transaction poolers.
- `pipe.stage(GuestFeedStage, rows, index_on=(GuestFeedStage.email,), analyze=True)` emits `CREATE TEMP TABLE`, `UNNEST` bulk insert, temp index creation, and `ANALYZE` inside the exact same pipeline wave as `MERGE ... RETURNING`.
- `pg.merge_action()` returns `'INSERT'` or `'UPDATE'` alongside `pg.old(...)` and `pg.new(...)` deltas in the same response.

{{code: staging_and_merge_import#GuestFeedStage}}

{{code: staging_and_merge_import#merge_nightly_ota_feed}}

!!! tip "Direct pools & zero catalog churn"
    On direct connections (`pool_mode="direct"`), `on_commit="delete_rows"` keeps the temp table and index initialized per connection so subsequent batches skip `CREATE TEMP TABLE` and `CREATE INDEX` altogether (zero `pg_attribute` catalog churn). See `tests/staging/README.md` for both modes.

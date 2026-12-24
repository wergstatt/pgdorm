# Chapter 13 — The Nightly Feed

<!-- dorm:hero -->
**Act III · Chapter 13** · 🕛 Month 6 · 00:00 · ⏱ 6 min read · 🥜🥜🥜🥜◌

`temp=OnCommit.DROP tables` · `pipe.stage()` · `pgd.merge()` · `merge_action()` · `MERGE … RETURNING`

▶ Run it yourself: [`examples/staging_and_merge_import.py`](../../examples/staging_and_merge_import.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Month 6, 00:00. The travel-agency partner just dropped its nightly batch of guest updates and newcomers.*
>
> **🦒 Gerald (smug):** Easy! Loop over the file, run a `SELECT` to see if each email exists, then `INSERT` or `UPDATE` — and log the old surname with another `SELECT` first!
>
> **🦏 Rocco (neutral):** If you create a session-scoped temp table behind my transaction pooler, it's going to collide with the next tenant. Use `ON COMMIT DROP` or stay outside.
>
> **🦛 Otis (happy):** Stage the whole feed in a `pg_temp` table with `ON COMMIT DROP`, index it, analyze it, and run `MERGE … RETURNING OLD/NEW` — all inside **one round trip**.

## The mission

Nightly batch syncs are the classic place where `for`-loops turn into 30-minute lock storms. Maya needs a feed importer that:

1. declares a typed ephemeral staging table (`temp=pgd.enums.OnCommit.DROP`) that is safe even behind PgBouncer transaction pooling,
2. creates, populates (via `UNNEST`), indexes, and `ANALYZE`s the staging table inside a pipelined transaction,
3. reconciles the staged rows into `Guest` with `pgd.merge(...)`, reporting every `INSERT` / `UPDATE` action and `OLD → NEW` change in the **same 1 RTT**.

> [!WARNING]
> **🦒 Gerald's plan**
>
> One `SELECT` + one `INSERT`/`UPDATE` per feed row. Ten thousand partner records become 20,000 round trips, half-applied state if the script crashes at row 4,812, and no clean audit log of which surnames actually changed.

## 1. Define a typed `pg_temp` staging table

Temporary staging tables don't need a permanent `<table_name>_id` primary key (`temp=pgd.enums.OnCommit.*` is an explicit exemption). Setting `temp=pgd.enums.OnCommit.DROP` ensures PostgreSQL drops the table automatically when the transaction finishes — required whenever you sit behind a transaction pooler like PgBouncer:

<!-- dorm:schema StageGuestFeed -->
```python title="examples/schema/ · StageGuestFeed"
class StageGuestFeed(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    email: Col[str]
    first_name: Col[str]
    last_name: Col[str]
    species_type_id: Col[Species]
    country: Col[str | None] = pgd.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pgd.col(default=0)
    reinforced_floor: Col[bool] = pgd.col(default=False)
    extra_peanuts: Col[bool] = pgd.col(default=False)
    mud_bath_access: Col[bool] = pgd.col(default=False)
    pillow: Col[str | None] = pgd.col(default=None)
    marketing_opt_in: Col[bool] = pgd.col(default=False)
```
<!-- /dorm:schema -->

## 2. Stage, index, analyze, and `MERGE … RETURNING` in 1 RTT

Now combine `pipe.stage(...)` with `pgd.merge(Guest)` inside `tx.pipeline(commit=True)`:

<!-- dorm:code staging_and_merge_import#sync_ota_feed -->
```python title="examples/staging_and_merge_import.py · sync_ota_feed" hl_lines="25 28 29"
async def sync_ota_feed(pool: pgd.Pool, feed_rows: list[StageGuestFeed]) -> None:
    merge_stmt = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(last_name=StageGuestFeed.last_name, country=StageGuestFeed.country)
        .when_not_matched_insert(by_name=True)
        .returning(
            pgd.merge_action(), Guest.email, pgd.old(Guest.last_name), pgd.new(Guest.last_name)
        )
        .tag("examples.merge_ota_guests")
    )

    # BEGIN + CREATE TEMP (ON COMMIT DROP) + UNNEST + INDEX + ANALYZE + MERGE + COMMIT = 1 RTT!
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            StageGuestFeed,
            feed_rows,
            pgd.StageOptions(index_on=(StageGuestFeed.email,), analyze=True),
        )
        h_deltas = pipe.add(merge_stmt)

    deltas = sorted(h_deltas.all(), key=lambda r: r[1])
    print(f"merged {len(deltas)} feed rows in {tr.rtts} RTT ({tr.statement_count} stmts):")
    # => merged 2 feed rows in 1 RTT (7 stmts):
    for action, email, old_last, new_last in deltas:
        print(f"  {action} {email}: {old_last} -> {new_last}")
        # =>   UPDATE jumbo@savanna.org: Kalahari -> Kalahari-Okavango
        # =>   INSERT zuri@serengeti.org: None -> Serengeti
```
<!-- /dorm:code -->

**What just happened**

- `pipe.stage(StageGuestFeed, feed_rows, pgd.StageOptions(index_on=(StageGuestFeed.email,), analyze=True))` queues `CREATE TEMP TABLE … ON COMMIT DROP`, bulk `UNNEST` insert, `CREATE INDEX`, and `ANALYZE` directly into the pipeline.
- Immediately after, `pipe.add(merge_stmt)` runs `MERGE INTO "guest" USING "pg_temp"."stage_guest_feed"` with `WHEN MATCHED THEN UPDATE` and `WHEN NOT MATCHED THEN INSERT`. Passing `by_name=True` resolves every `StageGuestFeed` column onto `Guest` automatically at query-build time — catching typos, incompatible PG types, or missing required columns early while letting new columns added to both tables propagate automatically (with `exclude=(...)` and explicit keyword overrides when needed).
- `.returning(pgd.merge_action(), Guest.email, pgd.old(Guest.last_name), pgd.new(Guest.last_name))` pairs `merge_action()` with PostgreSQL's `OLD`/`NEW` `RETURNING` aliases so you know both the exact action (`UPDATE` vs `INSERT`) and the before/after surname (`Kalahari -> Kalahari-Okavango`, `None -> Serengeti`).
- Count the network cost: **7 statements (`BEGIN`, `CREATE TEMP TABLE`, `INSERT`, `CREATE INDEX`, `ANALYZE`, `MERGE`, `COMMIT`) in 1 single round trip** (`tr.rtts == 1`)!

Look at the exact `MERGE` statement PostgreSQL executed:

<!-- dorm:sql staging_and_merge_import match="MERGE INTO" -->
```sql
-- captured live from PostgreSQL · examples/__wire__/staging_and_merge_import.sql
MERGE INTO desk.guest AS t
USING pg_temp.stage_guest_feed AS s
ON t.email = s.email
WHEN MATCHED THEN
  UPDATE SET
    last_name = s.last_name,
    country = s.country
WHEN NOT MATCHED THEN
  INSERT (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
  VALUES (s.email, s.first_name, s.last_name, s.species_type_id, s.country, s.loyalty_tier_type_id, s.peanut_points, s.reinforced_floor, s.extra_peanuts, s.mud_bath_access, s.pillow, s.marketing_opt_in)
RETURNING
  merge_action(),
  t.email,
  OLD.last_name,
  NEW.last_name
/* op:examples.merge_ota_guests */;
```
<!-- /dorm:sql -->

> [!TIP]
> **🦛 Otis's basement: `OnCommit.DROP` vs `OnCommit.DELETE_ROWS`**
>
> On a direct connection pool, `temp=pgd.enums.OnCommit.DELETE_ROWS` lets pgdorm create a temp table once per backend connection and reuse it across transactions. Behind a transaction pooler (`Pool.connect(..., pool_mode=pgd.enums.PoolMode.TRANSACTION)`), every transaction might land on a different PostgreSQL backend — so pgdorm refuses `OnCommit.DELETE_ROWS` loudly at runtime and steers you to `OnCommit.DROP`, which leaves every connection spotless at `COMMIT`.

## What PostgreSQL actually received

<!-- dorm:wire staging_and_merge_import -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 8 statements in 2 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 7 statements pipelined ──
BEGIN;
CREATE TEMP TABLE IF NOT EXISTS stage_guest_feed (
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  species_type_id INTEGER NOT NULL,
  country TEXT,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  reinforced_floor BOOLEAN NOT NULL DEFAULT false,
  extra_peanuts BOOLEAN NOT NULL DEFAULT false,
  mud_bath_access BOOLEAN NOT NULL DEFAULT false,
  pillow TEXT,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false
) ON COMMIT DROP;
INSERT INTO pg_temp.stage_guest_feed (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, ord)
ORDER BY u.ord;
-- → 2 affected
CREATE INDEX IF NOT EXISTS idx_stage_guest_feed_email
  ON pg_temp.stage_guest_feed (email);
ANALYZE pg_temp.stage_guest_feed;
MERGE INTO desk.guest AS t
USING pg_temp.stage_guest_feed AS s
ON t.email = s.email
WHEN MATCHED THEN
  UPDATE SET
    last_name = s.last_name,
    country = s.country
WHEN NOT MATCHED THEN
  INSERT (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
  VALUES (s.email, s.first_name, s.last_name, s.species_type_id, s.country, s.loyalty_tier_type_id, s.peanut_points, s.reinforced_floor, s.extra_peanuts, s.mud_bath_access, s.pillow, s.marketing_opt_in)
RETURNING
  merge_action(),
  t.email,
  OLD.last_name,
  NEW.last_name
/* op:examples.merge_ota_guests */;
-- → 2 rows
COMMIT;

-- ── round trip 2 ──
SELECT count(*)
FROM desk.guest;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Declared a typed `pg_temp` staging table with `temp=pgd.enums.OnCommit.DROP`
> - [x] Staged, indexed, and analyzed partner rows inside a 1-RTT pipeline with `pipe.stage()`
> - [x] Reconciled inserts and updates atomically with `pgd.merge()`
> - [x] Audited exact actions (`merge_action()`) and before/after deltas (`OLD`/`NEW`)

> [!TIP]
> **🧪 Try it yourself**
>
> Add a third `StageGuestFeed` row for Pip (`pip@borneo.org`) updating her `last_name` and run the script. Notice `tr.rtts` stays `1` and `tr.statement_count` stays `7`.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/staging/test_staging.py`](../../tests/integration/staging/test_staging.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** When you only need targeted multi-table mutations rather than a full `MERGE`, use `Update.from_(...)`, `Delete.using(...)`, or `Insert.from_select(...)` — see the [Queries & DML Reference](../reference/queries-and-dml.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Porto's front desk just saw Lisbon's private desk notes because someone forgot a `WHERE dormitory_id = ...`. NEVER AGAIN. Enforce tenant isolation inside PostgreSQL itself — and don't break Rocco's pooler!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 12 · Mapping the Empire](12_hierarchy_regions_cte.md) | [Chapter 14 · Lisbon Can't See Porto →](14_multitenancy_rls.md) |
<!-- /dorm:nav -->

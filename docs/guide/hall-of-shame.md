# The Zero-SQL Hall of Shame

> *What's the wildest thing you might expect to write in `pgdorm` under a strict zero-raw-SQL & O(1)-SQL-shape policy — and proof that it still compiles to 1-RTT canonical PostgreSQL 18+ SQL.*

`pgdorm` intentionally has **no** `text()`, `raw()`, `execute_raw()`, or `query_raw()` escape hatch. Every query in this page is a live-verified, 1-RTT PostgreSQL 18+ statement from the `hall_of_shame` example, type-checked with `ty` and `mypy --strict`.

---

## Exhibit 1 (🌶️🌶️) — The Timezone Business-Hours Classifier

Classify UTC timestamps in Lisbon local time into `"weekend"`, `"business"`, or `"after_hours"` in 1 RTT:

- `pg.extract("ISODOW", ...)` and `pg.extract("HOUR", ...)` return `Expr[Decimal]` because PostgreSQL's `EXTRACT` returns `numeric`. `ty` and `mypy --strict` therefore require explicit `Decimal(6)` / `Decimal(9)` bounds instead of silently mixing `int` and `numeric`.
- `.in_any([Decimal(6), Decimal(7)])` emits `= ANY($2)` with a single typed array parameter instead of variable-length `IN ($2, $3)`, preserving O(1) prepared-statement shapes.

<!-- dorm:code hall_of_shame#exhibit_business_hours -->
```python title="examples/402_hall_of_shame.py · exhibit_business_hours"
async def exhibit_business_hours(pool: pg.Pool) -> None:
    local_ts = DormEvent.occurred_at.at_time_zone("Europe/Lisbon")
    isodow = pg.extract("ISODOW", local_ts)
    hour = pg.extract("HOUR", local_ts)
    bucket = (
        pg.case(
            (isodow.in_any([Decimal(6), Decimal(7)]), "weekend"),
            (hour.between(Decimal(9), Decimal(17)), "business"),
            else_="after_hours",
        )
    ).alias("bucket")

    async with pool.trace() as tr:
        rows = await pool.all(
            pg.select(DormEvent)
            .columns(DormEvent.guest_name, bucket)
            .order_by(DormEvent.dorm_event_id.asc())
        )
    assert tr.rtts == 1
    print(f"exhibit 1 ({tr.rtts} RTT): {rows}")
```
<!-- /dorm:code -->

---

## Exhibit 2 (🌶️🌶️🌶️) — The 2-CTE Gap-and-Island Streak Detector

Find every guest's consecutive-night stay streaks of at least 2 nights using `LAG`, a `CASE` boundary flag, a running `SUM(...) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)`, and a `HAVING COUNT(*) >= 2` aggregation.

**What you'd write in raw SQL:**

```sql
WITH ordered AS (
  SELECT guest_name, stay_day,
         CASE WHEN (stay_day - LAG(stay_day) OVER (PARTITION BY guest_name ORDER BY stay_day)) = 1
              THEN 0 ELSE 1 END AS is_new
  FROM stay_checkin
),
islands AS (
  SELECT guest_name, stay_day,
         SUM(is_new) OVER (
           PARTITION BY guest_name ORDER BY stay_day
           ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
         ) AS island_id
  FROM ordered
)
SELECT guest_name, MIN(stay_day), MAX(stay_day), COUNT(*)
FROM islands
GROUP BY guest_name, island_id
HAVING COUNT(*) >= 2;
```

**The zero-SQL `pgdorm` AST (1 RTT, statically typed):**

<!-- dorm:code hall_of_shame#exhibit_gap_and_island -->
```python title="examples/402_hall_of_shame.py · exhibit_gap_and_island"
async def exhibit_gap_and_island(pool: pg.Pool) -> None:
    prev_day = pg.lag(StayCheckin.stay_day).over(
        partition_by=[StayCheckin.guest_name],
        order_by=[StayCheckin.stay_day.asc()],
    )
    ordered = pg.cte(
        "ordered",
        pg.select(StayCheckin).columns(
            StayCheckin.guest_name,
            StayCheckin.stay_day,
            pg.case(
                (pg.cast(StayCheckin.stay_day - prev_day, "int4") == 1, 0),
                else_=1,
            ).alias("is_new"),
        ),
    )
    frame = pg.rows_between("unbounded_preceding", "current_row")
    islands = pg.cte(
        "islands",
        pg.select(ordered).columns(
            ordered.col("guest_name"),
            ordered.col("stay_day"),
            pg.sum(ordered.col("is_new"))
            .over(
                partition_by=[ordered.col("guest_name")],
                order_by=[ordered.col("stay_day").asc()],
                frame=frame,
            )
            .alias("island_id"),
        ),
    )
    async with pool.trace() as tr:
        streaks = await pool.all(
            pg.with_(
                ordered,
                islands,
                query=pg.select(islands)
                .columns(
                    islands.col("guest_name"),
                    pg.min(islands.col("stay_day")).alias("start_day"),
                    pg.max(islands.col("stay_day")).alias("end_day"),
                    pg.count().alias("nights"),
                )
                .group_by(islands.col("guest_name"), islands.col("island_id"))
                .having(pg.count() >= 2)
                .order_by(islands.col("guest_name").asc(), pg.min(islands.col("stay_day")).asc()),
            )
        )
    assert tr.rtts == 1
    print(f"exhibit 2 ({tr.rtts} RTT): {[(g, n) for g, _s, _e, n in streaks]}")
```
<!-- /dorm:code -->

---

## Exhibit 3 (🌶️🌶️🌶️🌶️) — The Recursive Hierarchy Cube Rollup

Walk a self-referencing wing tree with PostgreSQL's `WITH RECURSIVE ... SEARCH DEPTH FIRST ... CYCLE ... SET is_cycle USING path`, filter out cycles, and aggregate across `GROUP BY ROLLUP(...)` with `GROUPING(...)` bitmasks and conditional `SUM(...) FILTER (WHERE ...)`:

<!-- dorm:code hall_of_shame#exhibit_recursive_cube -->
```python title="examples/402_hall_of_shame.py · exhibit_recursive_cube"
async def exhibit_recursive_cube(pool: pg.Pool) -> None:
    tree = pg.recursive_cte(
        "wing_tree",
        base=pg.select(WingNode)
        .columns(
            WingNode.wing_node_id,
            WingNode.region_code,
            WingNode.tier,
            WingNode.beds,
        )
        .where(WingNode.parent_wing_id.is_null()),
        step=lambda ref: (
            pg.select(WingNode)
            .join_cte(ref, WingNode.parent_wing_id, ref.col("wing_node_id"))
            .columns(
                WingNode.wing_node_id,
                WingNode.region_code,
                WingNode.tier,
                WingNode.beds,
            )
        ),
        search=("depth", ["wing_node_id"], "depth_ord"),
        cycle=(["wing_node_id"], "is_cycle", "path"),
    )
    async with pool.trace() as tr:
        rollup_rows = await pool.all(
            pg.with_(
                tree,
                query=pg.select(tree)
                .columns(
                    tree.col("region_code"),
                    tree.col("tier"),
                    pg.grouping(tree.col("region_code"), tree.col("tier")).alias("grp_mask"),
                    pg.sum(tree.col("beds")).filter(tree.col("tier") == "vip").alias("vip_beds"),
                    pg.sum(tree.col("beds")).alias("total_beds"),
                )
                .where(tree.col("is_cycle") == False)  # noqa: E712
                .group_by(pg.rollup(tree.col("region_code"), tree.col("tier")))
                .order_by(
                    pg.grouping(tree.col("region_code"), tree.col("tier")).asc(),
                    tree.col("region_code").asc(),
                    tree.col("tier").asc(),
                ),
            )
        )
    assert tr.rtts == 1
    summary = [(t, m, str(tot)) for _r, t, m, _v, tot in rollup_rows]
    print(f"exhibit 3 ({tr.rtts} RTT): {summary}")
```
<!-- /dorm:code -->

---

## Exhibit 4 (🌶️🌶️🌶️🌶️) — The Hybrid Full-Text + SQL/JSON Path Concierge Ranker

Blend cover-density full-text ranking (`pg.ts_rank_cd`) with a `CASE`-based `jsonb_path_exists` VIP multiplier and `pg.coalesce` / `pg.greatest` floor clamping — all in a single 1-RTT statement:

<!-- dorm:code hall_of_shame#exhibit_hybrid_fts_jsonpath -->
```python title="examples/402_hall_of_shame.py · exhibit_hybrid_fts_jsonpath"
async def exhibit_hybrid_fts_jsonpath(pool: pg.Pool) -> None:
    vec = pg.to_tsvector(ConciergeItem.body, config="english")
    q_ts = pg.websearch_to_tsquery("mud spa OR peanuts", config="english")
    vip_boost = pg.case(
        (pg.jsonb_path_exists(ConciergeItem.meta, "$.vip ? (@ == true)"), 2.0),
        else_=1.0,
    )
    blended = pg.greatest(pg.coalesce(pg.ts_rank_cd(vec, q_ts), 0.0) * vip_boost, 0.01)

    async with pool.trace() as tr:
        ranked = await pool.all(
            pg.select(ConciergeItem)
            .columns(ConciergeItem.title, blended.alias("score"))
            .where(
                pg.and_(
                    vec.ts_match(q_ts),
                    pg.jsonb_path_exists(ConciergeItem.meta, "$.wing.floor"),
                )
            )
            .order_by(blended.desc(), ConciergeItem.concierge_item_id.asc())
        )
    assert tr.rtts == 1
    print(f"exhibit 4 ({tr.rtts} RTT): {[t for t, _s in ranked]}")
```
<!-- /dorm:code -->

---

## Exhibit 5 (🌶️🌶️🌶️🌶️) — Single-Statement Lock-Free Queue Claim & Atomic Archive

Two classic concurrency patterns that usually force developers out of an ORM:

1. **Lock-free job claim**: `WITH candidate AS (SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1) UPDATE ... FROM candidate ... RETURNING ...`
2. **Atomic archive**: `WITH purged AS (DELETE ... USING ... RETURNING ...) INSERT INTO ... SELECT ... RETURNING ...`

<!-- dorm:code hall_of_shame#exhibit_queue_claim_and_archive -->
```python title="examples/402_hall_of_shame.py · exhibit_queue_claim_and_archive"
async def exhibit_queue_claim_and_archive(pool: pg.Pool) -> None:
    # 1. Single-statement lock-free queue claim: FOR UPDATE SKIP LOCKED + UPDATE ... FROM.
    candidate = pg.cte(
        "candidate",
        pg.select(DispatchJob)
        .columns(DispatchJob.dispatch_job_id)
        .where(DispatchJob.state == "queued")
        .order_by(DispatchJob.priority.desc(), DispatchJob.dispatch_job_id.asc())
        .for_update(skip_locked=True)
        .limit(1),
    )
    async with pool.trace() as tr_claim:
        claimed = await pool.all(
            pg.with_(
                candidate,
                query=pg.update(DispatchJob)
                .from_(candidate)
                .set(state="claimed")
                .where(DispatchJob.dispatch_job_id == candidate.col("dispatch_job_id"))
                .returning(DispatchJob.wing_code, DispatchJob.state, DispatchJob.priority),
            )
        )
    assert tr_claim.rtts == 1

    # 2. Writable CTE atomic archive: DELETE ... USING ... RETURNING -> INSERT ... SELECT.
    purged = pg.cte(
        "purged",
        pg.delete(DispatchJob)
        .using(WingNode)
        .where(
            pg.and_(
                DispatchJob.wing_code == WingNode.code,
                DispatchJob.state == "done",
            )
        )
        .returning(DispatchJob.wing_code, DispatchJob.priority),
    )
    async with pool.trace() as tr_arch:
        archived = await pool.all(
            pg.with_(
                purged,
                query=pg.insert(DispatchArchive)
                .from_select(
                    pg.select(purged).columns(purged.col("wing_code"), purged.col("priority"))
                )
                .returning(DispatchArchive.wing_code, DispatchArchive.priority),
            )
        )
    assert tr_arch.rtts == 1
    print(f"exhibit 5 ({tr_claim.rtts}+{tr_arch.rtts} RTTs): claimed={claimed} archived={archived}")
```
<!-- /dorm:code -->

---

## Exhibit 6 (🌶️🌶️🌶️🌶️🌶️) — Correlated `LATERAL` Top-K + `WITHIN GROUP` Percentiles + Deep JSONB Surgery

Join each wing to its top-2 concierge items via `LEFT JOIN LATERAL`, filter JSONB payloads with `.json_has_all_keys(...)` (`?&`), extract nested strings with `.json_path_text(...)` (`#>>`), and aggregate with `pg.percentile_cont(0.95, order_by=...)` and ordered `pg.string_agg(...)`:

<!-- dorm:code hall_of_shame#exhibit_lateral_percentiles_jsonb -->
```python title="examples/402_hall_of_shame.py · exhibit_lateral_percentiles_jsonb"
async def exhibit_lateral_percentiles_jsonb(pool: pg.Pool) -> None:
    top_two = pg.lateral(
        pg.select(ConciergeItem)
        .columns(
            ConciergeItem.title,
            ConciergeItem.fee,
            ConciergeItem.meta.json_path_text("wing", "floor").alias("floor"),
        )
        .where(
            pg.and_(
                ConciergeItem.wing_code == WingNode.code,
                ConciergeItem.meta.json_has_all_keys(["vip", "wing"]),
            )
        )
        .order_by(ConciergeItem.fee.desc())
        .limit(2),
        alias="top_two",
    )
    async with pool.trace() as tr:
        rows = await pool.all(
            pg.select(WingNode)
            .join_lateral(top_two, kind="left")
            .columns(
                WingNode.code,
                pg.percentile_cont(0.95, order_by=top_two.col("fee", Decimal).asc()).alias(
                    "p95_fee"
                ),
                pg.string_agg(
                    top_two.col("floor", str),
                    ",",
                    order_by=[top_two.col("fee", Decimal).desc()],
                ).alias("floors"),
            )
            .where(WingNode.parent_wing_id.is_not_null())
            .group_by(WingNode.code)
            .order_by(WingNode.code.asc())
        )
    assert tr.rtts == 1
    print(f"exhibit 6 ({tr.rtts} RTT): {[(c, p95, fl) for c, p95, fl in rows]}")
```
<!-- /dorm:code -->

---

## Where Zero-SQL Draws the Hard Line

Zero-SQL is a deliberate architectural boundary, not a claim that Python should replace every PostgreSQL feature. `pgdorm` intentionally **never** expresses the following in Python AST:

- **Server-side procedural code**: `CREATE FUNCTION ... LANGUAGE plpgsql`, stored procedures, and anonymous `DO $$ ... $$` blocks.
- **Trigger definitions & event triggers**: `CREATE TRIGGER ... EXECUTE FUNCTION ...`.
- **Unmodeled C-extension DDL**: custom operator classes, foreign data wrappers, or extension-specific storage DDL outside `pgdorm`'s schema IR.

When your database owns views, triggers, or PL/pgSQL functions alongside `pgdorm`-managed tables, declare them as `UnmanagedObject` in `pgdorm.migrate` so the migration planner respects their dependency graph without attempting to drop or overwrite them.

### Further Reading

- [Queries & DML Reference](../reference/queries-and-dml.md)
- [Expressions & Functions Reference](../reference/expressions-and-functions.md)
- [Coming From Other ORMs](../guide/coming-from-other-orms.md)

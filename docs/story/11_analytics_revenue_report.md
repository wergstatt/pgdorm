# Act III · Chapter 11 — Revenue Analytics (`FILTER`, `ROLLUP`, Windows & `QUALIFY`)

With a second dormitory open in Porto, management wants a morning revenue digest: gross revenue and peanut-bar revenue per city *plus* a grand total, alongside each city's biggest single folio charge and its running total.

Everything runs inside PostgreSQL 18 using typed ORM expressions — zero raw SQL strings, zero pulling thousands of rows into Python just to call `sum()`.

## Multi-City Folio Fixtures

{{code: analytics_revenue_report#seed_multi_city_folios}}

## `ROLLUP` + `GROUPING` + `FILTER`, Window Frames, `CASE` & `.qualify(...)`

- **`pg.sum(Charge.amount).filter(...)`** compiles to standard SQL `FILTER (WHERE ...)` — cleaner and faster than `SUM(CASE WHEN ...)` hacks.
- **`pg.rollup(Dormitory.city)` + `pg.grouping(Dormitory.city)`** produces per-city totals and the grand total (`is_total = 1`) in one scan.
- **`.qualify(rn == 1)`** brings Snowflake/DuckDB-style window filtering to PostgreSQL via a deterministic subquery rewrite, paired with typed `pg.rows_between("unbounded_preceding", "current_row")` window frames and `pg.case(...)` tier bucketing.

{{code: analytics_revenue_report#run_revenue_reports}}

!!! note "Deep Dive"
    See `tests/sql/analytics/README.md` for `CUBE`, `GROUPING SETS`, `lag`/`lead`, and `QUALIFY` SQL snapshots.

# Deep-Dive SQL Branch Coverage: CTEs, MERGE & Migration Internals

**Problem:** The [SQL Branch Coverage guide](../guide/sql-branch-coverage.md) introduces `sql_coverage()` on compact `WHERE`, `CASE`, `LEFT JOIN`, and `ON CONFLICT` examples. What do compiled shadow probes look like when you throw genuinely elaborate multi-clause SQL at them — `WITH` CTEs, aggregate `FILTER (WHERE ...)`, `GROUP BY` / `HAVING`, pipelined `MERGE` with guarded arms, or `pgdorm.migrate`'s own `pg_catalog` introspection and rollback ledger queries?

> [!NOTE]
> **Why `examples/__probes__/` is source-scoped by default:** Normal tutorial examples scope `SqlCoverageRecorder` to `sources=(example_path,)` — just like `pytest --cov=myapp` excludes standard-library and ORM internals — so application readers see *their* SQL branches rather than dozens of internal `pg_catalog` lookups. This recipe explicitly passes `sources=("pgdorm.migrate",)` as well, spotlighting the most instructive probes inline and keeping the complete live transcript in one collapsible block at the bottom.

---

## 1. Multi-clause `WITH` CTE, `LEFT JOIN`, `FILTER`, `HAVING`, and `CASE`

This step runs a single `ShapeHash` (`cookbook.dorm_occupancy_health`) combining a `WITH` CTE, `FILTER (WHERE ...)`, two `LEFT JOIN`s, `COALESCE`, a 3-way `CASE`, outer `WHERE ... = ANY($1)`, and post-aggregation `HAVING` — first on a sparse single-dormitory seed (exposing every untested SQL branch), then after seeding the missing edge cases to close 100% of branches:

<!-- dorm:code cookbook_probing_complex_and_migration_sql#probe_cte_aggregates_and_having -->
```python title="examples/cookbook_probing_complex_and_migration_sql.py · probe_cte_aggregates_and_having" hl_lines="10 98"
async def probe_cte_aggregates_and_having(pool: pg.Pool) -> None:
    # Measure an elaborate CTE + LEFT JOIN + FILTER + HAVING + CASE query before and after seeding.
    with sql_coverage() as sparse_cov:
        sparse_rows = await pool.all(_build_occupancy_health_query(0))
    sparse_q = sparse_cov.report().queries[0]
    print(
        f"sparse seed: rows={len(sparse_rows)} "
        f"branches={sparse_q.covered_count}/{sparse_q.total_count} ({sparse_q.coverage_pct:.1f}%)"
    )
    # => sparse seed: rows=1 branches=8/17 (47.1%)

    # Add an empty planned dorm (OPO), a 1-room boutique dorm (MAD), and a non-Iberian dorm (PAR).
    (guest_id,) = await pool.one(
        pg.select(Guest).columns(Guest.guest_id).where(Guest.email == "jumbo@savanna.org")
    )
    async with pool.transaction() as tx:
        added_dorms = await tx.all(
            pg.insert_many(
                Dormitory,
                [
                    Dormitory(
                        code="OPO",
                        name="Douro Planned House",
                        city="Porto",
                        country="PT",
                        timezone="Europe/Lisbon",
                        city_tax=Decimal("3.00"),
                        opened_on=date(2026, 9, 1),
                    ),
                    Dormitory(
                        code="MAD",
                        name="Retiro Boutique House",
                        city="Madrid",
                        country="ES",
                        timezone="Europe/Madrid",
                        city_tax=Decimal("3.50"),
                        opened_on=date(2025, 6, 1),
                    ),
                    Dormitory(
                        code="PAR",
                        name="Seine House",
                        city="Paris",
                        country="FR",
                        timezone="Europe/Paris",
                        city_tax=Decimal("5.00"),
                        opened_on=date(2025, 1, 1),
                    ),
                ],
            ).returning(Dormitory)
        )
        mad_dorm = next(d for d in added_dorms if d.code == "MAD")
        await tx.execute(
            pg.insert(Room).values(
                Room(
                    dormitory_id=mad_dorm.dormitory_id,
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.PRIVATE,
                    max_weight_kg=6_000,
                    max_guests=2,
                )
            )
        )
        await tx.execute(
            pg.insert_many(
                Booking,
                [
                    Booking(
                        dormitory_id=mad_dorm.dormitory_id,
                        primary_guest_id=guest_id,
                        booking_status_type_id=BookingStatus.CANCELLED,
                        booking_channel_type_id=BookingChannel.DIRECT,
                        stay=pg.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 3)),
                        reference_code="BK-MAD-CANCEL",
                    ),
                    Booking(
                        dormitory_id=mad_dorm.dormitory_id,
                        primary_guest_id=guest_id,
                        booking_status_type_id=BookingStatus.CONFIRMED,
                        booking_channel_type_id=BookingChannel.DIRECT,
                        stay=pg.Range(lower=date(2026, 8, 4), upper=date(2026, 8, 6)),
                        reference_code="BK-VOID",
                    ),
                ],
            )
        )

    # Re-run the exact same ShapeHash with min_rooms=0 and min_rooms=2 to close every SQL branch.
    with sql_coverage() as full_cov:
        all_iberian = await pool.all(_build_occupancy_health_query(0))
        hubs_only = await pool.all(_build_occupancy_health_query(2))
    full_q = full_cov.report().queries[0]
    assert full_q.covered_count == full_q.total_count
    print(
        f"full seed: rows={len(all_iberian)} hubs={[r[0] for r in hubs_only]} "
        f"branches={full_q.covered_count}/{full_q.total_count} ({full_q.coverage_pct:.1f}%)"
    )
    # => full seed: rows=3 hubs=['LIS'] branches=17/17 (100.0%)
```
<!-- /dorm:code -->

### Spotlight: compiled shadow probe for `cookbook.dorm_occupancy_health`

Notice how `pgdorm` hoists the user's CTE (`dorm_stays`), wraps the outer query's pre-aggregation branches and post-aggregation `HAVING` / `CASE` / `COALESCE` branches into a single unnamed `SELECT ARRAY[...]` inside `SAVEPOINT _pgdorm_cov`, and guards every inner expression with a 2-valued short-circuit barrier:

<!-- dorm:probe cookbook_probing_complex_and_migration_sql match="dorm_stays" -->
```sql title="examples/__probes__/cookbook_probing_complex_and_migration_sql.sql · dorm_stays"
-- ══ query 1 · examples/cookbook_probing_complex_and_migration_sql.py:88 (probe_cte_aggregates_and_having) ══
-- coverage: 17/17 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   WITH dorm_stays AS (
--     SELECT dormitory_id AS dormitory_id, count(*) AS total_stays, count(*) FILTER (WHERE booking_status_type_id = $1) AS confirmed_stays
--     FROM desk.booking
--     WHERE reference_code <> $2
--     GROUP BY dormitory_id
--   )
--   SELECT dormitory.code, count(room.room_id), coalesce(dorm_stays.confirmed_stays, $3), CASE WHEN count(room.room_id) >= $4 THEN $5 WHEN count(room.room_id) >= $6 THEN $7 ELSE $8 END
--   FROM core.dormitory
--   LEFT JOIN ops.room USING (dormitory_id)
--   LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
--   WHERE dormitory.country = ANY($9)
--   GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
--   HAVING count(room.room_id) >= $10
--   ORDER BY dormitory.code ASC
--
-- branches (17 total):
--   [ 1] [HIT  3x] where_predicate:true       — reference_code <> $1
--   [ 2] [HIT  2x] where_predicate:false      — reference_code <> $1
--   [ 3] [HIT  3x] agg_filter_predicate:true  — booking_status_type_id = $1
--   [ 4] [HIT  2x] agg_filter_predicate:false — booking_status_type_id = $1
--   [ 5] [HIT  3x] join_match:matched         — LEFT JOIN room
--   [ 6] [HIT  2x] join_match:unmatched       — LEFT JOIN room
--   [ 7] [HIT  3x] join_match:matched         — LEFT JOIN dorm_stays
--   [ 8] [HIT  2x] join_match:unmatched       — LEFT JOIN dorm_stays
--   [ 9] [HIT  3x] where_predicate:true       — dormitory.country = ANY($1)
--   [10] [HIT  2x] where_predicate:false      — dormitory.country = ANY($1)
--   [11] [HIT  3x] coalesce_arg:arg[0]        — dorm_stays.confirmed_stays
--   [12] [HIT  1x] coalesce_arg:arg[1]        — $1
--   [13] [HIT  3x] case_arm:when[0]           — count(room.room_id) >= $1
--   [14] [HIT  1x] case_arm:when[1]           — count(room.room_id) >= $1
--   [15] [HIT  1x] case_arm:else              — ELSE $1
--   [16] [HIT  3x] having_predicate:true      — count(room.room_id) >= $1
--   [17] [HIT  1x] having_predicate:false     — count(room.room_id) >= $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH dorm_stays AS (
  SELECT dormitory_id AS dormitory_id, count(*) AS total_stays, count(*) FILTER (WHERE booking_status_type_id = $1) AS confirmed_stays -- [ 1] HIT
  FROM desk.booking
  WHERE reference_code <> $2
  GROUP BY dormitory_id
),
_cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (reference_code <> $3) IS TRUE) > 0, -- [ 2] HIT
    count(*) FILTER (WHERE (reference_code <> $4) IS FALSE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE CASE WHEN (reference_code <> $5) IS TRUE THEN (booking_status_type_id = $6) IS TRUE ELSE false END) > 0, -- [ 4] HIT
    count(*) FILTER (WHERE CASE WHEN (reference_code <> $7) IS TRUE THEN (booking_status_type_id = $8) IS FALSE ELSE false END) > 0 -- [ 5] HIT
  ] AS b
  FROM desk.booking
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE room.room_id IS NOT NULL) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE room.room_id IS NULL) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE dorm_stays._cov_j1 IS NOT NULL) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE dorm_stays._cov_j1 IS NULL) > 0, -- [ 9] HIT
    count(*) FILTER (WHERE (dormitory.country = ANY($9)) IS TRUE) > 0, -- [10] HIT
    count(*) FILTER (WHERE (dormitory.country = ANY($10)) IS FALSE) > 0 -- [11] HIT
  ] AS b
  FROM core.dormitory
  LEFT JOIN ops.room USING (dormitory_id)
  LEFT JOIN (SELECT true AS _cov_j1, * FROM dorm_stays) AS dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
),
_cov_p2 AS (
  SELECT ARRAY[count(*) FILTER (WHERE _c0) > 0, count(*) FILTER (WHERE _c1) > 0] AS b -- [12] HIT
  FROM (
    SELECT ((count(room.room_id) >= $11) IS TRUE) AS _c0, ((count(room.room_id) >= $12) IS FALSE) AS _c1
    FROM core.dormitory
    LEFT JOIN ops.room USING (dormitory_id)
    LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
    WHERE dormitory.country = ANY($13)
    GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
  ) AS _cov_g
),
_cov_p3 AS (
  SELECT ARRAY[count(*) FILTER (WHERE _c0) > 0, count(*) FILTER (WHERE _c1) > 0, count(*) FILTER (WHERE _c2) > 0, count(*) FILTER (WHERE _c3) > 0, count(*) FILTER (WHERE _c4) > 0] AS b -- [13] HIT
  FROM (
    SELECT ((dorm_stays.confirmed_stays) IS NOT NULL) AS _c0, (CASE WHEN (dorm_stays.confirmed_stays) IS NULL THEN ($14) IS NOT NULL ELSE false END) AS _c1, ((count(room.room_id) >= $15) IS TRUE) AS _c2, (CASE WHEN (count(room.room_id) >= $16) IS NOT TRUE THEN (count(room.room_id) >= $17) IS TRUE ELSE false END) AS _c3, (CASE WHEN (count(room.room_id) >= $18) IS NOT TRUE THEN CASE WHEN (count(room.room_id) >= $19) IS NOT TRUE THEN true ELSE false END ELSE false END) AS _c4
    FROM core.dormitory
    LEFT JOIN ops.room USING (dormitory_id)
    LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
    WHERE dormitory.country = ANY($20)
    GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
    HAVING count(room.room_id) >= $21
  ) AS _cov_b
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3;
```
<!-- /dorm:probe -->

---

## 2. Pre-image shadow probes on pipelined `MERGE`

`MERGE` mutates rows in place, so `pgdorm` compiles a pre-mutation CTE shadow probe (`_cov_msrc_0`) on the staged `pg_temp` source right before the `MERGE` executes inside the same 1-RTT transaction pipeline. `pool.trace()` still observes `tr.rtts == 1`:

<!-- dorm:code cookbook_probing_complex_and_migration_sql#probe_pipelined_merge_arms -->
```python title="examples/cookbook_probing_complex_and_migration_sql.py · probe_pipelined_merge_arms" hl_lines="54"
async def probe_pipelined_merge_arms(pool: pg.Pool) -> None:
    # Prove all MERGE arms (matched-update TRUE, matched-update FALSE, not-matched INSERT) in 1 RTT.
    feed_rows = [
        StageGuestFeed(
            email="jumbo@savanna.org",
            first_name="Jumbo",
            last_name="Kalahari",
            species_type_id=Species.SAVANNA,
            country="BW",
            peanut_points=50,
        ),
        StageGuestFeed(
            email="pip@borneo.org",
            first_name="Pip",
            last_name="Kinabatangan",
            species_type_id=Species.PYGMY,
            country="MY",
            peanut_points=250,
        ),
        StageGuestFeed(
            email="nala@serengeti.org",
            first_name="Nala",
            last_name="Serengeti",
            species_type_id=Species.SAVANNA,
            country="TZ",
            peanut_points=180,
        ),
    ]
    merge_q = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            peanut_points=pg.greatest(Guest.peanut_points, StageGuestFeed.peanut_points),
        )
        .when_not_matched_insert(by_name=True)
        .returning(pg.merge_action(), Guest.email)
        .tag("cookbook.merge_loyalty_feed")
    )

    with sql_coverage() as merge_cov:
        async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.stage(StageGuestFeed, feed_rows)
            h_merged = pipe.add(merge_q)

    actions = sorted((str(a), str(e).split("@")[0]) for a, e in h_merged.all())
    report = merge_cov.report()
    assert tr.rtts == 1
    assert report.coverage_pct == 100.0
    print(
        f"merge ({tr.rtts} RTT): rows={len(actions)} "
        f"branches={report.covered_branches}/{report.total_branches} ({report.coverage_pct:.1f}%)"
    )
    # => merge (1 RTT): rows=3 branches=2/2 (100.0%)
```
<!-- /dorm:code -->

### Spotlight: compiled shadow probe for `cookbook.merge_loyalty_feed`

<!-- dorm:probe cookbook_probing_complex_and_migration_sql match="cookbook.merge_loyalty_feed" -->
```sql title="examples/__probes__/cookbook_probing_complex_and_migration_sql.sql · cookbook.merge_loyalty_feed"
-- ══ query 6 · examples/cookbook_probing_complex_and_migration_sql.py:228 (probe_pipelined_merge_arms) [cookbook.merge_loyalty_feed] ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: before_main
--
-- application SQL:
--   MERGE INTO desk.guest AS t
--   USING pg_temp.stage_guest_feed AS s
--   ON t.email = s.email
--   WHEN MATCHED THEN
--     UPDATE SET peanut_points = greatest(t.peanut_points, s.peanut_points)
--   WHEN NOT MATCHED THEN
--     INSERT (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
--     VALUES (s.email, s.first_name, s.last_name, s.species_type_id, s.country, s.loyalty_tier_type_id, s.peanut_points, s.preferences, s.marketing_opt_in)
--   RETURNING merge_action(), t.email
--   /* op:cookbook.merge_loyalty_feed */
--
-- branches (2 total):
--   [ 1] [HIT  1x] merge_arm:clause[0]:matched   — WHEN MATCHED
--   [ 2] [HIT  1x] merge_arm:clause[1]:unmatched — WHEN NOT MATCHED
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_mgsrc_0 AS (
  SELECT * FROM pg_temp.stage_guest_feed AS _ms
),
_cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE t.email IS NOT NULL) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE NOT (t.email IS NOT NULL)) > 0 -- [ 2] HIT
  ] AS b
  FROM _cov_mgsrc_0 AS s
  LEFT JOIN desk.guest AS t ON t.email = s.email
)
SELECT _cov_p0.b
FROM _cov_p0;
```
<!-- /dorm:probe -->

---

## 3. Turning `sql_coverage` onto `pgdorm.migrate` itself

Because `pgdorm.migrate` expresses every catalog lookup, lease claim, and rollback transition through `pgdorm`'s own typed ORM (zero raw SQL), pointing `sql_coverage(sources=("pgdorm.migrate",))` at `pgm.baseline_schema`, `pgm.upgrade_schema`, and `pgm.rollback_schema` probes the migration engine itself:

<!-- dorm:code cookbook_probing_complex_and_migration_sql#probe_migration_framework_internals -->
```python title="examples/cookbook_probing_complex_and_migration_sql.py · probe_migration_framework_internals" hl_lines="42"
async def probe_migration_framework_internals(pool: pg.Pool) -> None:
    # Point sql_coverage directly at pgdorm.migrate across baseline, upgrade, and atomic rollback.
    m1 = pgm.Migration(version="20260901_000001", title="baseline_desk", ops=())
    m2 = pgm.Migration(
        version="20260902_000002",
        title="add_booking_audit_note",
        ops=(
            pgm.AddColumn(
                table="booking",
                column=pgm.ColumnSnapshot(name="audit_note", pg_type="TEXT", nullable=True),
            ),
        ),
    )

    with sql_coverage(sources=("pgdorm.migrate",)) as mig_cov:
        await pgm.baseline_schema(
            pool,
            RECIPE_TABLES,
            schema="desk",
            schemas=("core", "desk", "ops"),
            title="baseline_desk",
            as_of=m1,
        )
        await pgm.upgrade_schema(pool, (m1, m2), schema="desk", schemas=("core", "desk", "ops"))
        rolled = await pgm.rollback_schema(
            pool,
            steps=1,
            schema="desk",
            allow_destructive=True,
            options=pgm.RollbackOptions(schemas=("core", "desk", "ops"), tables=RECIPE_TABLES),
        )

    report = mig_cov.report()
    assert report.probe_error_queries == ()
    assert report.unacknowledged_unprobeable_queries == ()
    assert len(report.acknowledged_unprobeable_queries) == 1
    print(
        f"pgdorm.migrate: queries={len(report.queries)} "
        f"branches={report.covered_branches}/{report.total_branches} ({report.coverage_pct:.1f}%) "
        f"ack={len(report.acknowledged_unprobeable_queries)} rolled={len(rolled)}"
    )
    # => pgdorm.migrate: queries=34 branches=105/145 (72.4%) ack=1 rolled=1
```
<!-- /dorm:code -->

### Spotlight A: 18-branch correlated `NOT EXISTS` rollback claim (`begin_rollback`)

To prevent TOCTOU races when two runners attempt to roll back or upgrade concurrently, `begin_rollback` executes an atomic `UPDATE _pgdorm.migration ... WHERE ... AND NOT (EXISTS (SELECT 1 FROM _pgdorm.migration AS newer WHERE ...))`. `pgdorm` probes the outer `dml_match`, outer `WHERE` conjunction, `EXISTS` emptiness, and inner correlated predicates in one pass:

<!-- dorm:probe cookbook_probing_complex_and_migration_sql match="begin_rollback" -->
```sql title="examples/__probes__/cookbook_probing_complex_and_migration_sql.sql · begin_rollback"
-- ══ query 37 · python/pgdorm/migrate/_exec/_ledger.py:407 (begin_rollback) ══
-- coverage: 12/18 branches (66.7%) · 1 exec · timing: before_main
--
-- application SQL:
--   UPDATE _pgdorm.migration
--   SET
--     migration_status_type_id = $1,
--     locked_by = $2,
--     lease_expires_at = $3
--   WHERE migration_id = $4 AND migration_status_type_id = $5 AND NOT EXISTS (
--     SELECT 1
--     FROM _pgdorm.migration AS newer
--     WHERE newer.target_schema = $6 AND newer.migration_status_type_id = $7 AND newer.migration_id > $8
--   )
--   RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--
-- branches (18 total):
--   [ 1] [HIT  1x] dml_match:non_zero_rows   — UPDATE migration
--   [ 2] [MISS 0x] dml_match:zero_rows       — UPDATE migration                                                                                                                                                                                                          (always non_zero_rows)
--   [ 3] [HIT  1x] where_clause:kept         — migration_id = $1 AND migration_status_type_id = $2 AND NOT EXISTS (
  SELECT 1
  FROM _pgdorm.migration AS newer
  WHERE newer.target_schema = $3 AND newer.migration_status_type_id = $4 AND newer.migration_id > $5
)
--   [ 4] [HIT  1x] where_clause:filtered_out — migration_id = $1 AND migration_status_type_id = $2 AND NOT EXISTS (
  SELECT 1
  FROM _pgdorm.migration AS newer
  WHERE newer.target_schema = $3 AND newer.migration_status_type_id = $4 AND newer.migration_id > $5
)
--   [ 5] [HIT  1x] where_predicate:true      — migration_id = $1
--   [ 6] [HIT  1x] where_predicate:false     — migration_id = $1
--   [ 7] [HIT  1x] where_predicate:true      — migration_status_type_id = $1
--   [ 8] [MISS 0x] where_predicate:false     — migration_status_type_id = $1                                                                                                                                                                                             (always true)
--   [ 9] [HIT  1x] where_predicate:true      — NOT EXISTS (
  SELECT 1
  FROM _pgdorm.migration AS newer
  WHERE newer.target_schema = $1 AND newer.migration_status_type_id = $2 AND newer.migration_id > $3
)
--   [10] [MISS 0x] where_predicate:false     — NOT EXISTS (
  SELECT 1
  FROM _pgdorm.migration AS newer
  WHERE newer.target_schema = $1 AND newer.migration_status_type_id = $2 AND newer.migration_id > $3
)                                                          (always true)
--   [11] [MISS 0x] where_clause:kept         — newer.target_schema = $1 AND newer.migration_status_type_id = $2 AND newer.migration_id > $3                                                                                                                              (always filtered_out)
--   [12] [HIT  1x] where_clause:filtered_out — newer.target_schema = $1 AND newer.migration_status_type_id = $2 AND newer.migration_id > $3
--   [13] [HIT  1x] where_predicate:true      — newer.target_schema = $1
--   [14] [HIT  1x] where_predicate:false     — newer.target_schema = $1
--   [15] [HIT  1x] where_predicate:true      — newer.migration_status_type_id = $1
--   [16] [MISS 0x] where_predicate:false     — newer.migration_status_type_id = $1                                                                                                                                                                                       (always true)
--   [17] [MISS 0x] where_predicate:true      — newer.migration_id > $1                                                                                                                                                                                                   (always false)
--   [18] [HIT  1x] where_predicate:false     — newer.migration_id > $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (migration_id = $1 AND migration_status_type_id = $2 AND NOT EXISTS ( -- [ 3] HIT
    SELECT 1
    FROM _pgdorm.migration AS newer
    WHERE newer.target_schema = $3 AND newer.migration_status_type_id = $4 AND newer.migration_id > $5
  )) IS TRUE) > 0,
    count(*) FILTER (WHERE (migration_id = $6 AND migration_status_type_id = $7 AND NOT EXISTS ( -- [ 4] HIT
    SELECT 1
    FROM _pgdorm.migration AS newer
    WHERE newer.target_schema = $8 AND newer.migration_status_type_id = $9 AND newer.migration_id > $10
  )) IS NOT TRUE) > 0,
    count(*) FILTER (WHERE (migration_id = $11) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (migration_id = $12) IS FALSE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE CASE WHEN (migration_id = $13) IS NOT FALSE THEN (migration_status_type_id = $14) IS TRUE ELSE false END) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE CASE WHEN (migration_id = $15) IS NOT FALSE THEN (migration_status_type_id = $16) IS FALSE ELSE false END) > 0, -- [ 8] MISS
    count(*) FILTER (WHERE CASE WHEN (migration_id = $17 AND migration_status_type_id = $18) IS NOT FALSE THEN (NOT EXISTS ( -- [ 9] HIT
    SELECT 1
    FROM _pgdorm.migration AS newer
    WHERE newer.target_schema = $19 AND newer.migration_status_type_id = $20 AND newer.migration_id > $21
  )) IS TRUE ELSE false END) > 0,
    count(*) FILTER (WHERE CASE WHEN (migration_id = $22 AND migration_status_type_id = $23) IS NOT FALSE THEN (NOT EXISTS ( -- [10] MISS
    SELECT 1
    FROM _pgdorm.migration AS newer
    WHERE newer.target_schema = $24 AND newer.migration_status_type_id = $25 AND newer.migration_id > $26
  )) IS FALSE ELSE false END) > 0
  ] AS b, ARRAY[
    count(*) FILTER (WHERE (migration_id = $27 AND migration_status_type_id = $28) IS NOT FALSE) > 0 -- [11] MISS
  ] AS g
  FROM _pgdorm.migration
),
_cov_p1 AS (
  SELECT CASE WHEN _cov_p0.g[1] THEN (
    SELECT ARRAY[
      count(*) FILTER (WHERE (newer.target_schema = $29 AND newer.migration_status_type_id = $30 AND newer.migration_id > $31) IS TRUE) > 0, -- [12] HIT
      count(*) FILTER (WHERE (newer.target_schema = $32 AND newer.migration_status_type_id = $33 AND newer.migration_id > $34) IS NOT TRUE) > 0, -- [13] HIT
      count(*) FILTER (WHERE (newer.target_schema = $35) IS TRUE) > 0, -- [14] HIT
      count(*) FILTER (WHERE (newer.target_schema = $36) IS FALSE) > 0, -- [15] HIT
      count(*) FILTER (WHERE CASE WHEN (newer.target_schema = $37) IS NOT FALSE THEN (newer.migration_status_type_id = $38) IS TRUE ELSE false END) > 0, -- [16] MISS
      count(*) FILTER (WHERE CASE WHEN (newer.target_schema = $39) IS NOT FALSE THEN (newer.migration_status_type_id = $40) IS FALSE ELSE false END) > 0, -- [17] MISS
      count(*) FILTER (WHERE CASE WHEN (newer.target_schema = $41 AND newer.migration_status_type_id = $42) IS NOT FALSE THEN (newer.migration_id > $43) IS TRUE ELSE false END) > 0, -- [18] HIT
      count(*) FILTER (WHERE CASE WHEN (newer.target_schema = $44 AND newer.migration_status_type_id = $45) IS NOT FALSE THEN (newer.migration_id > $46) IS FALSE ELSE false END) > 0
    ]
    FROM _pgdorm.migration AS newer
  ) ELSE array_fill(false, ARRAY[8]) END AS b
  FROM _cov_p0
)
SELECT _cov_p0.b || _cov_p1.b
FROM _cov_p0, _cov_p1;
```
<!-- /dorm:probe -->

### Spotlight B: Honest non-100% — structurally unreachable defensive invariant (`record_baseline`)

`record_baseline` pipelines `INSERT INTO _pgdorm.migration (status = RUNNING)` immediately followed by `UPDATE _pgdorm.migration SET status = APPLIED WHERE target_schema = $1 AND status = RUNNING` in a single 1-RTT implicit transaction. Because the preceding `INSERT` in that exact pipeline either just inserted the `RUNNING` row or aborted the pipeline on `UniqueViolationError`, `dml_match:zero_rows` on the `UPDATE` is structurally unreachable by design — and `pgdorm` reports it honestly as `MISS dml_match:zero_rows` rather than faking 100%:

<!-- dorm:probe cookbook_probing_complex_and_migration_sql match="dml_match:zero_rows" -->
```sql title="examples/__probes__/cookbook_probing_complex_and_migration_sql.sql · dml_match:zero_rows"
-- ══ query 32 · python/pgdorm/migrate/_exec/_ledger.py:230 (acquire_running) ══
-- coverage: 5/11 branches (45.5%) · 2 execs · timing: before_main
--
-- application SQL:
--   UPDATE _pgdorm.migration
--   SET
--     migration_status_type_id = $1,
--     finished_at = $2,
--     error_detail = $3
--   WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6
--
-- branches (11 total):
--   [ 1] [MISS 0x] dml_match:non_zero_rows   — UPDATE migration                                                                (always zero_rows)
--   [ 2] [HIT  2x] dml_match:zero_rows       — UPDATE migration
--   [ 3] [MISS 0x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < $3  (always filtered_out)
--   [ 4] [HIT  2x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < $3
--   [ 5] [HIT  2x] where_predicate:true      — target_schema = $1
--   [ 6] [HIT  2x] where_predicate:false     — target_schema = $1
--   [ 7] [MISS 0x] where_predicate:true      — migration_status_type_id = $1                                                   (always false)
--   [ 8] [HIT  2x] where_predicate:false     — migration_status_type_id = $1
--   [ 9] [MISS 0x] where_predicate:true      — lease_expires_at < $1                                                           (never evaluated)
--   [10] [MISS 0x] where_predicate:false     — lease_expires_at < $1                                                           (never evaluated)
--   [11] [MISS 0x] where_predicate:unknown   — lease_expires_at < $1                                                           (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < $3) IS TRUE) > 0, -- [ 3] MISS
  count(*) FILTER (WHERE (target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6) IS NOT TRUE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE (target_schema = $7) IS TRUE) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE (target_schema = $8) IS FALSE) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $9) IS NOT FALSE THEN (migration_status_type_id = $10) IS TRUE ELSE false END) > 0, -- [ 7] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $11) IS NOT FALSE THEN (migration_status_type_id = $12) IS FALSE ELSE false END) > 0, -- [ 8] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $13 AND migration_status_type_id = $14) IS NOT FALSE THEN (lease_expires_at < $15) IS TRUE ELSE false END) > 0, -- [ 9] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $16 AND migration_status_type_id = $17) IS NOT FALSE THEN (lease_expires_at < $18) IS FALSE ELSE false END) > 0, -- [10] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $19 AND migration_status_type_id = $20) IS NOT FALSE THEN (lease_expires_at < $21) IS NULL ELSE false END) > 0 -- [11] MISS
]
FROM _pgdorm.migration;
```
<!-- /dorm:probe -->

### Spotlight C: Acknowledged unprobeable query (`volatile_function:currval`)

In the same 1-RTT pipeline, `_event_insert` chains `currval()` to the preceding `INSERT INTO _pgdorm.migration`. Because `currval()` is volatile and session-dependent, `pgdorm` excludes it from the coverable denominator and requires an explicit `.allow_unprobeable(reason=...)` acknowledgement so `--pgdorm-sql-cov-fail-on-unprobeable` passes cleanly:

<!-- dorm:probe cookbook_probing_complex_and_migration_sql match="volatile_function:currval" -->
```sql title="examples/__probes__/cookbook_probing_complex_and_migration_sql.sql · volatile_function:currval"
-- ══ query 34 · python/pgdorm/migrate/_exec/_ledger.py:232 (acquire_running) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
--   VALUES (currval(pg_get_serial_sequence('_pgdorm.migration', 'migration_id')), $1, $2, $3, $4)
--
-- SKIP: unprobeable (volatile_function:currval, ack: uses currval() chained to preceding pipelined migration INSERT in 1 RTT) — excluded from coverable denominator
```
<!-- /dorm:probe -->

### Honest scorecard: `pgdorm`'s own 99.1% (`336/339`) CI gate

Across `pgdorm`'s entire internal test battery (135 internal query shapes, 59 branchless), CI enforces `--fail-on-unprobeable` and a `>= 99.0%` floor. Rather than fabricating 100%, every single remaining gap is accounted for:

| Query | Status | Why it is honestly uncovered / excluded |
| :--- | :--- | :--- |
| `_ledger.py:record_baseline` (`UPDATE migration`) | `MISS dml_match:zero_rows` | Preceding pipelined `INSERT (status = RUNNING)` in the same 1-RTT transaction guarantees >= 1 row or aborts the pipeline. |
| `_doctor.py:_run_write_probes` (`UPDATE pgdorm_doctor_stage`) | `MISS dml_match:zero_rows` | Preceding pipelined `INSERT` into `pg_temp.pgdorm_doctor_stage` in the same transaction guarantees the target row exists. |
| `_ext_filter.py:fetch_schemas_rels_and_exts` (`pg_proc.prokind = ANY($1)`) | `MISS where_predicate:false` | Filters managed-schema routines to functions/procedures (`'f'`, `'p'`), excluding custom C/SQL aggregates (`'a'`) and window functions (`'w'`). |
| `_ledger.py:acquire_running` (`_event_insert`) | `SKIP (ack)` · `volatile_function:currval` | Uses `currval()` chained to the preceding pipelined migration `INSERT` in 1 RTT. |
| `_doctor.py:_probe_pg18_and_catalog` | `SKIP (ack)` · `volatile_function:uuidv7` | Probes native PostgreSQL volatile `uuidv7()` generation. |

---

## 4. Full live wire & probe transcripts

Expand either block below to inspect every statement sent to PostgreSQL and every compiled shadow probe captured during this recipe (`examples/__probes__/cookbook_probing_complex_and_migration_sql.sql`):

<!-- dorm:wire cookbook_probing_complex_and_migration_sql -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 106 statements in 28 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
WITH dorm_stays AS (
  SELECT dormitory_id AS dormitory_id, count(*) AS total_stays, count(*) FILTER (WHERE booking_status_type_id = $1) AS confirmed_stays
  FROM desk.booking
  WHERE reference_code <> $2
  GROUP BY dormitory_id
)
SELECT dormitory.code, count(room.room_id), coalesce(dorm_stays.confirmed_stays, $3), CASE WHEN count(room.room_id) >= $4 THEN $5 WHEN count(room.room_id) >= $6 THEN $7 ELSE $8 END
FROM core.dormitory
LEFT JOIN ops.room USING (dormitory_id)
LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
WHERE dormitory.country = ANY($9)
GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
HAVING count(room.room_id) >= $10
ORDER BY dormitory.code ASC;
-- → 1 row

-- ── round trip 2 ──
SELECT guest_id
FROM desk.guest
WHERE email = $1;
-- → 1 row

-- ── round trip 3 · 2 statements pipelined ──
BEGIN;
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, ord)
ORDER BY u.ord
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 3 rows

-- ── round trip 4 ──
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8);
-- → 1 affected

-- ── round trip 5 ──
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5
FROM unnest($1, $2, $3, $4, $5, $6) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, ord)
ORDER BY u.ord;
-- → 2 affected

-- ── round trip 6 ──
COMMIT;

-- ── round trip 7 ──
WITH dorm_stays AS (
  SELECT dormitory_id AS dormitory_id, count(*) AS total_stays, count(*) FILTER (WHERE booking_status_type_id = $1) AS confirmed_stays
  FROM desk.booking
  WHERE reference_code <> $2
  GROUP BY dormitory_id
)
SELECT dormitory.code, count(room.room_id), coalesce(dorm_stays.confirmed_stays, $3), CASE WHEN count(room.room_id) >= $4 THEN $5 WHEN count(room.room_id) >= $6 THEN $7 ELSE $8 END
FROM core.dormitory
LEFT JOIN ops.room USING (dormitory_id)
LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
WHERE dormitory.country = ANY($9)
GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
HAVING count(room.room_id) >= $10
ORDER BY dormitory.code ASC;
-- → 3 rows

-- ── round trip 8 ──
WITH dorm_stays AS (
  SELECT dormitory_id AS dormitory_id, count(*) AS total_stays, count(*) FILTER (WHERE booking_status_type_id = $1) AS confirmed_stays
  FROM desk.booking
  WHERE reference_code <> $2
  GROUP BY dormitory_id
)
SELECT dormitory.code, count(room.room_id), coalesce(dorm_stays.confirmed_stays, $3), CASE WHEN count(room.room_id) >= $4 THEN $5 WHEN count(room.room_id) >= $6 THEN $7 ELSE $8 END
FROM core.dormitory
LEFT JOIN ops.room USING (dormitory_id)
LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
WHERE dormitory.country = ANY($9)
GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
HAVING count(room.room_id) >= $10
ORDER BY dormitory.code ASC;
-- → 1 row

-- ── round trip 9 · 6 statements pipelined ──
BEGIN;
CREATE TEMP TABLE IF NOT EXISTS stage_guest_feed (
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  species_type_id INTEGER NOT NULL,
  country TEXT,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false
) ON COMMIT DROP;
INSERT INTO pg_temp.stage_guest_feed (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, ord)
ORDER BY u.ord;
-- → 3 affected
ANALYZE pg_temp.stage_guest_feed;
MERGE INTO desk.guest AS t
USING pg_temp.stage_guest_feed AS s
ON t.email = s.email
WHEN MATCHED THEN
  UPDATE SET peanut_points = greatest(t.peanut_points, s.peanut_points)
WHEN NOT MATCHED THEN
  INSERT (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
  VALUES (s.email, s.first_name, s.last_name, s.species_type_id, s.country, s.loyalty_tier_type_id, s.peanut_points, s.preferences, s.marketing_opt_in)
RETURNING merge_action(), t.email
/* op:cookbook.merge_loyalty_feed */;
-- → 3 rows
COMMIT;

-- ── round trip 10 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id ASC;

-- ── round trip 11 · 6 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
-- → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 10 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_catalog.pg_get_viewdef(pg_class.oid)
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
SELECT pg_namespace.nspname, pg_proc.proname, pg_catalog.pg_get_function_identity_arguments(pg_proc.oid), pg_catalog.pg_get_functiondef(pg_proc.oid)
FROM pg_catalog.pg_proc
JOIN pg_catalog.pg_namespace ON pg_proc.pronamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_proc.prokind = ANY($2) AND NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $3
)
ORDER BY pg_namespace.nspname ASC, pg_proc.proname ASC, pg_proc.oid ASC;
-- → 3 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1;
-- → 354 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 5 rows

-- ── round trip 12 · 15 statements pipelined ──
SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated, atttypid, attndims, pg_catalog.col_description(attrelid, attnum)
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 58 rows
SELECT oid, pg_catalog.obj_description(oid, $1)
FROM pg_catalog.pg_class
WHERE oid = ANY($2);
-- → 10 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 14 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 86 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 23 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT view_nsp.nspname, view_cls.relname, view_cls.relkind, pg_depend.refobjid, pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3);
SELECT pg_type.oid, pg_namespace.nspname
FROM pg_catalog.pg_type
JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
WHERE pg_namespace.nspname <> $1;
-- → 204 rows
SELECT polrelid, polname
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC;
SELECT tgrelid, tgname, pg_catalog.pg_get_triggerdef(oid)
FROM pg_catalog.pg_trigger
WHERE tgrelid = ANY($1) AND tgisinternal = $2
ORDER BY tgrelid ASC, tgname ASC;
-- → 2 rows
SELECT species_type_id, code
FROM core.species_type
ORDER BY species_type_id ASC;
-- → 4 rows
SELECT room_category_type_id, code
FROM core.room_category_type
ORDER BY room_category_type_id ASC;
-- → 4 rows
SELECT loyalty_tier_type_id, code
FROM core.loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC;
-- → 4 rows
SELECT booking_status_type_id, code
FROM core.booking_status_type
ORDER BY booking_status_type_id ASC;
-- → 5 rows
SELECT booking_channel_type_id, code
FROM core.booking_channel_type
ORDER BY booking_channel_type_id ASC;
-- → 3 rows

-- ── round trip 13 · 3 statements pipelined ──
INSERT INTO _pgdorm.migration (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16);
-- → 1 affected
UPDATE _pgdorm.migration
SET migration_status_type_id = $1
WHERE target_schema = $2 AND migration_status_type_id = $3
RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration', 'migration_id')), $1, $2, $3, $4);
-- → 1 affected

-- … 66 more statements in examples/__wire__/cookbook_probing_complex_and_migration_sql.sql
```

</details>
<!-- /dorm:wire -->

<!-- dorm:probes cookbook_probing_complex_and_migration_sql -->
<details class="wire" markdown="1">
<summary>🔬 Compiled SQL coverage probes: 126/166 branches (75.9%) across 40 queries (captured live on PostgreSQL)</summary>

```sql
-- ══ query 1 · examples/cookbook_probing_complex_and_migration_sql.py:88 (probe_cte_aggregates_and_having) ══
-- coverage: 17/17 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   WITH dorm_stays AS (
--     SELECT dormitory_id AS dormitory_id, count(*) AS total_stays, count(*) FILTER (WHERE booking_status_type_id = $1) AS confirmed_stays
--     FROM desk.booking
--     WHERE reference_code <> $2
--     GROUP BY dormitory_id
--   )
--   SELECT dormitory.code, count(room.room_id), coalesce(dorm_stays.confirmed_stays, $3), CASE WHEN count(room.room_id) >= $4 THEN $5 WHEN count(room.room_id) >= $6 THEN $7 ELSE $8 END
--   FROM core.dormitory
--   LEFT JOIN ops.room USING (dormitory_id)
--   LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
--   WHERE dormitory.country = ANY($9)
--   GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
--   HAVING count(room.room_id) >= $10
--   ORDER BY dormitory.code ASC
--
-- branches (17 total):
--   [ 1] [HIT  3x] where_predicate:true       — reference_code <> $1
--   [ 2] [HIT  2x] where_predicate:false      — reference_code <> $1
--   [ 3] [HIT  3x] agg_filter_predicate:true  — booking_status_type_id = $1
--   [ 4] [HIT  2x] agg_filter_predicate:false — booking_status_type_id = $1
--   [ 5] [HIT  3x] join_match:matched         — LEFT JOIN room
--   [ 6] [HIT  2x] join_match:unmatched       — LEFT JOIN room
--   [ 7] [HIT  3x] join_match:matched         — LEFT JOIN dorm_stays
--   [ 8] [HIT  2x] join_match:unmatched       — LEFT JOIN dorm_stays
--   [ 9] [HIT  3x] where_predicate:true       — dormitory.country = ANY($1)
--   [10] [HIT  2x] where_predicate:false      — dormitory.country = ANY($1)
--   [11] [HIT  3x] coalesce_arg:arg[0]        — dorm_stays.confirmed_stays
--   [12] [HIT  1x] coalesce_arg:arg[1]        — $1
--   [13] [HIT  3x] case_arm:when[0]           — count(room.room_id) >= $1
--   [14] [HIT  1x] case_arm:when[1]           — count(room.room_id) >= $1
--   [15] [HIT  1x] case_arm:else              — ELSE $1
--   [16] [HIT  3x] having_predicate:true      — count(room.room_id) >= $1
--   [17] [HIT  1x] having_predicate:false     — count(room.room_id) >= $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH dorm_stays AS (
  SELECT dormitory_id AS dormitory_id, count(*) AS total_stays, count(*) FILTER (WHERE booking_status_type_id = $1) AS confirmed_stays -- [ 1] HIT
  FROM desk.booking
  WHERE reference_code <> $2
  GROUP BY dormitory_id
),
_cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (reference_code <> $3) IS TRUE) > 0, -- [ 2] HIT
    count(*) FILTER (WHERE (reference_code <> $4) IS FALSE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE CASE WHEN (reference_code <> $5) IS TRUE THEN (booking_status_type_id = $6) IS TRUE ELSE false END) > 0, -- [ 4] HIT
    count(*) FILTER (WHERE CASE WHEN (reference_code <> $7) IS TRUE THEN (booking_status_type_id = $8) IS FALSE ELSE false END) > 0 -- [ 5] HIT
  ] AS b
  FROM desk.booking
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE room.room_id IS NOT NULL) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE room.room_id IS NULL) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE dorm_stays._cov_j1 IS NOT NULL) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE dorm_stays._cov_j1 IS NULL) > 0, -- [ 9] HIT
    count(*) FILTER (WHERE (dormitory.country = ANY($9)) IS TRUE) > 0, -- [10] HIT
    count(*) FILTER (WHERE (dormitory.country = ANY($10)) IS FALSE) > 0 -- [11] HIT
  ] AS b
  FROM core.dormitory
  LEFT JOIN ops.room USING (dormitory_id)
  LEFT JOIN (SELECT true AS _cov_j1, * FROM dorm_stays) AS dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
),
_cov_p2 AS (
  SELECT ARRAY[count(*) FILTER (WHERE _c0) > 0, count(*) FILTER (WHERE _c1) > 0] AS b -- [12] HIT
  FROM (
    SELECT ((count(room.room_id) >= $11) IS TRUE) AS _c0, ((count(room.room_id) >= $12) IS FALSE) AS _c1
    FROM core.dormitory
    LEFT JOIN ops.room USING (dormitory_id)
    LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
    WHERE dormitory.country = ANY($13)
    GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
  ) AS _cov_g
),
_cov_p3 AS (
  SELECT ARRAY[count(*) FILTER (WHERE _c0) > 0, count(*) FILTER (WHERE _c1) > 0, count(*) FILTER (WHERE _c2) > 0, count(*) FILTER (WHERE _c3) > 0, count(*) FILTER (WHERE _c4) > 0] AS b -- [13] HIT
  FROM (
    SELECT ((dorm_stays.confirmed_stays) IS NOT NULL) AS _c0, (CASE WHEN (dorm_stays.confirmed_stays) IS NULL THEN ($14) IS NOT NULL ELSE false END) AS _c1, ((count(room.room_id) >= $15) IS TRUE) AS _c2, (CASE WHEN (count(room.room_id) >= $16) IS NOT TRUE THEN (count(room.room_id) >= $17) IS TRUE ELSE false END) AS _c3, (CASE WHEN (count(room.room_id) >= $18) IS NOT TRUE THEN CASE WHEN (count(room.room_id) >= $19) IS NOT TRUE THEN true ELSE false END ELSE false END) AS _c4
    FROM core.dormitory
    LEFT JOIN ops.room USING (dormitory_id)
    LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
    WHERE dormitory.country = ANY($20)
    GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
    HAVING count(room.room_id) >= $21
  ) AS _cov_b
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3;

-- ══ query 2 · examples/cookbook_probing_complex_and_migration_sql.py:97 (probe_cte_aggregates_and_having) ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT guest_id
--   FROM desk.guest
--   WHERE email = $1
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:true  — email = $1
--   [ 2] [HIT  1x] where_predicate:false — email = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (email = $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (email = $2) IS FALSE) > 0 -- [ 2] HIT
]
FROM desk.guest;

-- ══ query 3 · examples/cookbook_probing_complex_and_migration_sql.py:101 (probe_cte_aggregates_and_having) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
--   SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9
--   FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, ord)
--   ORDER BY u.ord
--   RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 4 · examples/cookbook_probing_complex_and_migration_sql.py:136 (probe_cte_aggregates_and_having) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
--   VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 5 · examples/cookbook_probing_complex_and_migration_sql.py:148 (probe_cte_aggregates_and_having) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
--   SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5
--   FROM unnest($1, $2, $3, $4, $5, $6) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, ord)
--   ORDER BY u.ord
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 6 · examples/cookbook_probing_complex_and_migration_sql.py:228 (probe_pipelined_merge_arms) [cookbook.merge_loyalty_feed] ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: before_main
--
-- application SQL:
--   MERGE INTO desk.guest AS t
--   USING pg_temp.stage_guest_feed AS s
--   ON t.email = s.email
--   WHEN MATCHED THEN
--     UPDATE SET peanut_points = greatest(t.peanut_points, s.peanut_points)
--   WHEN NOT MATCHED THEN
--     INSERT (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
--     VALUES (s.email, s.first_name, s.last_name, s.species_type_id, s.country, s.loyalty_tier_type_id, s.peanut_points, s.preferences, s.marketing_opt_in)
--   RETURNING merge_action(), t.email
--   /* op:cookbook.merge_loyalty_feed */
--
-- branches (2 total):
--   [ 1] [HIT  1x] merge_arm:clause[0]:matched   — WHEN MATCHED
--   [ 2] [HIT  1x] merge_arm:clause[1]:unmatched — WHEN NOT MATCHED
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_mgsrc_0 AS (
  SELECT * FROM pg_temp.stage_guest_feed AS _ms
),
_cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE t.email IS NOT NULL) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE NOT (t.email IS NOT NULL)) > 0 -- [ 2] HIT
  ] AS b
  FROM _cov_mgsrc_0 AS s
  LEFT JOIN desk.guest AS t ON t.email = s.email
)
SELECT _cov_p0.b
FROM _cov_p0;

-- ══ query 7 · python/pgdorm/migrate/_catalog/_boundary_pg.py:76 (find_live_cross_boundary_fks) ══
-- coverage: 6/6 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname
--   FROM pg_catalog.pg_class
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--
-- branches (6 total):
--   [ 1] [HIT  1x] where_clause:kept         — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--   [ 2] [HIT  1x] where_clause:filtered_out — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--   [ 3] [HIT  1x] where_predicate:true      — pg_namespace.nspname = ANY($1)
--   [ 4] [HIT  1x] where_predicate:false     — pg_namespace.nspname = ANY($1)
--   [ 5] [HIT  1x] where_predicate:true      — pg_class.relkind = ANY($1)
--   [ 6] [HIT  1x] where_predicate:false     — pg_class.relkind = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($3) AND pg_class.relkind = ANY($4)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($5)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($6)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($7)) IS NOT FALSE THEN (pg_class.relkind = ANY($8)) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($9)) IS NOT FALSE THEN (pg_class.relkind = ANY($10)) IS FALSE ELSE false END) > 0 -- [ 6] HIT
]
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid;

-- ══ query 8 · python/pgdorm/migrate/_catalog/_boundary_pg.py:87 (find_live_cross_boundary_fks) ══
-- coverage: 8/10 branches (80.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT conname, conrelid, confrelid
--   FROM pg_catalog.pg_constraint
--   WHERE contype = $1 AND conparentid = $2 AND (conrelid = ANY($3) OR confrelid = ANY($4))
--   ORDER BY conname ASC
--
-- branches (10 total):
--   [ 1] [HIT  1x] where_clause:kept         — contype = $1 AND conparentid = $2 AND (conrelid = ANY($3) OR confrelid = ANY($4))
--   [ 2] [HIT  1x] where_clause:filtered_out — contype = $1 AND conparentid = $2 AND (conrelid = ANY($3) OR confrelid = ANY($4))
--   [ 3] [HIT  1x] where_predicate:true      — contype = $1
--   [ 4] [HIT  1x] where_predicate:false     — contype = $1
--   [ 5] [HIT  1x] where_predicate:true      — conparentid = $1
--   [ 6] [MISS 0x] where_predicate:false     — conparentid = $1                                                                   (always true)
--   [ 7] [HIT  1x] where_predicate:true      — conrelid = ANY($1)
--   [ 8] [HIT  1x] where_predicate:false     — conrelid = ANY($1)
--   [ 9] [MISS 0x] where_predicate:true      — confrelid = ANY($1)                                                                (always false)
--   [10] [HIT  1x] where_predicate:false     — confrelid = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (contype = $1 AND conparentid = $2 AND (conrelid = ANY($3) OR confrelid = ANY($4))) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (contype = $5 AND conparentid = $6 AND (conrelid = ANY($7) OR confrelid = ANY($8))) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (contype = $9) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (contype = $10) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (contype = $11) IS NOT FALSE THEN (conparentid = $12) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (contype = $13) IS NOT FALSE THEN (conparentid = $14) IS FALSE ELSE false END) > 0, -- [ 6] MISS
  count(*) FILTER (WHERE CASE WHEN (contype = $15 AND conparentid = $16) IS NOT FALSE THEN (conrelid = ANY($17)) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (contype = $18 AND conparentid = $19) IS NOT FALSE THEN (conrelid = ANY($20)) IS FALSE ELSE false END) > 0, -- [ 8] HIT
  count(*) FILTER (WHERE CASE WHEN (contype = $21 AND conparentid = $22) IS NOT FALSE THEN CASE WHEN (conrelid = ANY($23)) IS NOT TRUE THEN (confrelid = ANY($24)) IS TRUE ELSE false END ELSE false END) > 0, -- [ 9] MISS
  count(*) FILTER (WHERE CASE WHEN (contype = $25 AND conparentid = $26) IS NOT FALSE THEN CASE WHEN (conrelid = ANY($27)) IS NOT TRUE THEN (confrelid = ANY($28)) IS FALSE ELSE false END ELSE false END) > 0 -- [10] HIT
]
FROM pg_catalog.pg_constraint;

-- ══ query 9 · python/pgdorm/migrate/_catalog/_ext_filter.py:178 (fetch_schemas_rels_and_exts) ══
-- coverage: 2/2 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT nspname
--   FROM pg_catalog.pg_namespace
--   WHERE nspname = ANY($1)
--   ORDER BY nspname ASC
--
-- branches (2 total):
--   [ 1] [HIT  3x] where_predicate:true  — nspname = ANY($1)
--   [ 2] [HIT  3x] where_predicate:false — nspname = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (nspname = ANY($1)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (nspname = ANY($2)) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_namespace;

-- ══ query 10 · python/pgdorm/migrate/_catalog/_ext_filter.py:184 (fetch_schemas_rels_and_exts) ══
-- coverage: 7/8 branches (87.5%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
--   FROM pg_catalog.pg_class
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
--   ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC
--
-- branches (8 total):
--   [ 1] [HIT  3x] where_clause:kept         — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
--   [ 2] [HIT  3x] where_clause:filtered_out — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
--   [ 3] [HIT  3x] where_predicate:true      — pg_namespace.nspname = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — pg_namespace.nspname = ANY($1)
--   [ 5] [HIT  3x] where_predicate:true      — pg_class.relkind = ANY($1)
--   [ 6] [HIT  3x] where_predicate:false     — pg_class.relkind = ANY($1)
--   [ 7] [HIT  3x] where_predicate:true      — pg_class.relispartition = $1
--   [ 8] [MISS 0x] where_predicate:false     — pg_class.relispartition = $1                                                                    (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($4) AND pg_class.relkind = ANY($5) AND pg_class.relispartition = $6) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($7)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($8)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($9)) IS NOT FALSE THEN (pg_class.relkind = ANY($10)) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($11)) IS NOT FALSE THEN (pg_class.relkind = ANY($12)) IS FALSE ELSE false END) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($13) AND pg_class.relkind = ANY($14)) IS NOT FALSE THEN (pg_class.relispartition = $15) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($16) AND pg_class.relkind = ANY($17)) IS NOT FALSE THEN (pg_class.relispartition = $18) IS FALSE ELSE false END) > 0 -- [ 8] MISS
]
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid;

-- ══ query 11 · python/pgdorm/migrate/_catalog/_ext_filter.py:202 (fetch_schemas_rels_and_exts) ══
-- coverage: 4/6 branches (66.7%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_catalog.pg_get_viewdef(pg_class.oid)
--   FROM pg_catalog.pg_class
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--   ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC
--
-- branches (6 total):
--   [ 1] [MISS 0x] where_clause:kept         — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)  (always filtered_out)
--   [ 2] [HIT  3x] where_clause:filtered_out — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--   [ 3] [HIT  3x] where_predicate:true      — pg_namespace.nspname = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — pg_namespace.nspname = ANY($1)
--   [ 5] [MISS 0x] where_predicate:true      — pg_class.relkind = ANY($1)                                     (always false)
--   [ 6] [HIT  3x] where_predicate:false     — pg_class.relkind = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)) IS TRUE) > 0, -- [ 1] MISS
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($3) AND pg_class.relkind = ANY($4)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($5)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($6)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($7)) IS NOT FALSE THEN (pg_class.relkind = ANY($8)) IS TRUE ELSE false END) > 0, -- [ 5] MISS
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($9)) IS NOT FALSE THEN (pg_class.relkind = ANY($10)) IS FALSE ELSE false END) > 0 -- [ 6] HIT
]
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid;

-- ══ query 12 · python/pgdorm/migrate/_catalog/_ext_filter.py:216 (fetch_schemas_rels_and_exts) ══
-- coverage: 6/8 branches (75.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_namespace.nspname, pg_proc.proname, pg_catalog.pg_get_function_identity_arguments(pg_proc.oid), pg_catalog.pg_get_functiondef(pg_proc.oid)
--   FROM pg_catalog.pg_proc
--   JOIN pg_catalog.pg_namespace ON pg_proc.pronamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname = ANY($1) AND pg_proc.prokind = ANY($2) AND NOT EXISTS (
--     SELECT 1
--     FROM pg_catalog.pg_depend AS ext_proc_dep
--     WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $3
--   )
--   ORDER BY pg_namespace.nspname ASC, pg_proc.proname ASC, pg_proc.oid ASC
--
-- branches (8 total):
--   [ 1] [HIT  3x] where_clause:kept         — pg_namespace.nspname = ANY($1) AND pg_proc.prokind = ANY($2) AND NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $3
)
--   [ 2] [HIT  3x] where_clause:filtered_out — pg_namespace.nspname = ANY($1) AND pg_proc.prokind = ANY($2) AND NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $3
)
--   [ 3] [HIT  3x] where_predicate:true      — pg_namespace.nspname = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — pg_namespace.nspname = ANY($1)
--   [ 5] [HIT  3x] where_predicate:true      — pg_proc.prokind = ANY($1)
--   [ 6] [MISS 0x] where_predicate:false     — pg_proc.prokind = ANY($1)                                                                                                                                                                                      (always true)
--   [ 7] [HIT  3x] where_predicate:true      — NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $1
)
--   [ 8] [MISS 0x] where_predicate:false     — NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $1
)                                                                   (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_proc.prokind = ANY($2) AND NOT EXISTS ( -- [ 1] HIT
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $3
)) IS TRUE) > 0,
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($4) AND pg_proc.prokind = ANY($5) AND NOT EXISTS ( -- [ 2] HIT
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $6
)) IS NOT TRUE) > 0,
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($7)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($8)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($9)) IS NOT FALSE THEN (pg_proc.prokind = ANY($10)) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($11)) IS NOT FALSE THEN (pg_proc.prokind = ANY($12)) IS FALSE ELSE false END) > 0, -- [ 6] MISS
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($13) AND pg_proc.prokind = ANY($14)) IS NOT FALSE THEN (NOT EXISTS ( -- [ 7] HIT
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $15
)) IS TRUE ELSE false END) > 0,
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($16) AND pg_proc.prokind = ANY($17)) IS NOT FALSE THEN (NOT EXISTS ( -- [ 8] MISS
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $18
)) IS FALSE ELSE false END) > 0
]
FROM pg_catalog.pg_proc
JOIN pg_catalog.pg_namespace ON pg_proc.pronamespace = pg_namespace.oid;

-- ══ query 13 · python/pgdorm/migrate/_catalog/_ext_filter.py:236 (fetch_schemas_rels_and_exts) ══
-- coverage: 2/2 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT objid, refobjid
--   FROM pg_catalog.pg_depend
--   WHERE deptype = $1
--
-- branches (2 total):
--   [ 1] [HIT  3x] where_predicate:true  — deptype = $1
--   [ 2] [HIT  3x] where_predicate:false — deptype = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (deptype = $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (deptype = $2) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_depend;

-- ══ query 14 · python/pgdorm/migrate/_catalog/_ext_filter.py:241 (fetch_schemas_rels_and_exts) ══
-- coverage: 0/0 branches (100.0%) · 3 execs
--
-- application SQL:
--   SELECT oid, extname
--   FROM pg_catalog.pg_extension
--   ORDER BY extname ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 15 · python/pgdorm/migrate/_catalog/_from_pg.py:355 (_introspect_target_schemas) ══
-- coverage: 8/8 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated, atttypid, attndims, pg_catalog.col_description(attrelid, attnum)
--   FROM pg_catalog.pg_attribute
--   WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
--   ORDER BY attrelid ASC, attnum ASC
--
-- branches (8 total):
--   [ 1] [HIT  3x] where_clause:kept         — attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
--   [ 2] [HIT  3x] where_clause:filtered_out — attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
--   [ 3] [HIT  3x] where_predicate:true      — attrelid = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — attrelid = ANY($1)
--   [ 5] [HIT  3x] where_predicate:true      — attnum > $1
--   [ 6] [HIT  3x] where_predicate:false     — attnum > $1
--   [ 7] [HIT  3x] where_predicate:true      — attisdropped = $1
--   [ 8] [HIT  1x] where_predicate:false     — attisdropped = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (attrelid = ANY($4) AND attnum > $5 AND attisdropped = $6) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (attrelid = ANY($7)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (attrelid = ANY($8)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (attrelid = ANY($9)) IS NOT FALSE THEN (attnum > $10) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (attrelid = ANY($11)) IS NOT FALSE THEN (attnum > $12) IS FALSE ELSE false END) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (attrelid = ANY($13) AND attnum > $14) IS NOT FALSE THEN (attisdropped = $15) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (attrelid = ANY($16) AND attnum > $17) IS NOT FALSE THEN (attisdropped = $18) IS FALSE ELSE false END) > 0 -- [ 8] HIT
]
FROM pg_catalog.pg_attribute;

-- ══ query 16 · python/pgdorm/migrate/_catalog/_from_pg.py:376 (_introspect_target_schemas) ══
-- coverage: 2/2 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT oid, pg_catalog.obj_description(oid, $1)
--   FROM pg_catalog.pg_class
--   WHERE oid = ANY($2)
--
-- branches (2 total):
--   [ 1] [HIT  3x] where_predicate:true  — oid = ANY($1)
--   [ 2] [HIT  3x] where_predicate:false — oid = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (oid = ANY($1)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (oid = ANY($2)) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_class;

-- ══ query 17 · python/pgdorm/migrate/_catalog/_from_pg.py:390 (_introspect_target_schemas) ══
-- coverage: 2/2 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
--   FROM pg_catalog.pg_attrdef
--   WHERE adrelid = ANY($1)
--
-- branches (2 total):
--   [ 1] [HIT  3x] where_predicate:true  — adrelid = ANY($1)
--   [ 2] [HIT  3x] where_predicate:false — adrelid = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (adrelid = ANY($1)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (adrelid = ANY($2)) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_attrdef;

-- ══ query 18 · python/pgdorm/migrate/_catalog/_from_pg.py:399 (_introspect_target_schemas) ══
-- coverage: 6/8 branches (75.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced
--   FROM pg_catalog.pg_constraint
--   WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
--   ORDER BY conname ASC
--
-- branches (8 total):
--   [ 1] [HIT  3x] where_clause:kept         — conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
--   [ 2] [HIT  3x] where_clause:filtered_out — conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
--   [ 3] [HIT  3x] where_predicate:true      — conrelid = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — conrelid = ANY($1)
--   [ 5] [HIT  3x] where_predicate:true      — conparentid = $1
--   [ 6] [MISS 0x] where_predicate:false     — conparentid = $1                                               (always true)
--   [ 7] [HIT  3x] where_predicate:true      — contype = ANY($1)
--   [ 8] [MISS 0x] where_predicate:false     — contype = ANY($1)                                              (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (conrelid = ANY($4) AND conparentid = $5 AND contype = ANY($6)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (conrelid = ANY($7)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (conrelid = ANY($8)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($9)) IS NOT FALSE THEN (conparentid = $10) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($11)) IS NOT FALSE THEN (conparentid = $12) IS FALSE ELSE false END) > 0, -- [ 6] MISS
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($13) AND conparentid = $14) IS NOT FALSE THEN (contype = ANY($15)) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($16) AND conparentid = $17) IS NOT FALSE THEN (contype = ANY($18)) IS FALSE ELSE false END) > 0 -- [ 8] MISS
]
FROM pg_catalog.pg_constraint;

-- ══ query 19 · python/pgdorm/migrate/_catalog/_from_pg.py:424 (_introspect_target_schemas) ══
-- coverage: 6/6 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct
--   FROM pg_catalog.pg_index
--   JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
--   JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
--   WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
--   ORDER BY idx_cls.relname ASC
--
-- branches (6 total):
--   [ 1] [HIT  3x] where_clause:kept         — pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
--   [ 2] [HIT  3x] where_clause:filtered_out — pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
--   [ 3] [HIT  3x] where_predicate:true      — pg_index.indrelid = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — pg_index.indrelid = ANY($1)
--   [ 5] [HIT  3x] where_predicate:true      — pg_index.indisprimary = $1
--   [ 6] [HIT  3x] where_predicate:false     — pg_index.indisprimary = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (pg_index.indrelid = ANY($3) AND pg_index.indisprimary = $4) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (pg_index.indrelid = ANY($5)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (pg_index.indrelid = ANY($6)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_index.indrelid = ANY($7)) IS NOT FALSE THEN (pg_index.indisprimary = $8) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_index.indrelid = ANY($9)) IS NOT FALSE THEN (pg_index.indisprimary = $10) IS FALSE ELSE false END) > 0 -- [ 6] HIT
]
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid;

-- ══ query 20 · python/pgdorm/migrate/_catalog/_from_pg.py:447 (_introspect_target_schemas) ══
-- coverage: 0/2 branches (0.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT partrelid, partstrat, partattrs
--   FROM pg_catalog.pg_partitioned_table
--   WHERE partrelid = ANY($1)
--
-- branches (2 total):
--   [ 1] [MISS 0x] where_predicate:true  — partrelid = ANY($1)  (never evaluated)
--   [ 2] [MISS 0x] where_predicate:false — partrelid = ANY($1)  (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (partrelid = ANY($1)) IS TRUE) > 0, -- [ 1] MISS
  count(*) FILTER (WHERE (partrelid = ANY($2)) IS FALSE) > 0 -- [ 2] MISS
]
FROM pg_catalog.pg_partitioned_table;

-- ══ query 21 · python/pgdorm/migrate/_catalog/_from_pg.py:456 (_introspect_target_schemas) ══
-- coverage: 2/8 branches (25.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT view_nsp.nspname, view_cls.relname, view_cls.relkind, pg_depend.refobjid, pg_depend.refobjsubid
--   FROM pg_catalog.pg_depend
--   JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
--   JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
--   JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
--   WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3)
--
-- branches (8 total):
--   [ 1] [MISS 0x] where_clause:kept         — pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3)  (always filtered_out)
--   [ 2] [HIT  3x] where_clause:filtered_out — pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3)
--   [ 3] [MISS 0x] where_predicate:true      — pg_depend.refobjid = ANY($1)                                                            (always false)
--   [ 4] [HIT  3x] where_predicate:false     — pg_depend.refobjid = ANY($1)
--   [ 5] [MISS 0x] where_predicate:true      — pg_depend.deptype = $1                                                                  (never evaluated)
--   [ 6] [MISS 0x] where_predicate:false     — pg_depend.deptype = $1                                                                  (never evaluated)
--   [ 7] [MISS 0x] where_predicate:true      — view_cls.relkind = ANY($1)                                                              (never evaluated)
--   [ 8] [MISS 0x] where_predicate:false     — view_cls.relkind = ANY($1)                                                              (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3)) IS TRUE) > 0, -- [ 1] MISS
  count(*) FILTER (WHERE (pg_depend.refobjid = ANY($4) AND pg_depend.deptype = $5 AND view_cls.relkind = ANY($6)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (pg_depend.refobjid = ANY($7)) IS TRUE) > 0, -- [ 3] MISS
  count(*) FILTER (WHERE (pg_depend.refobjid = ANY($8)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_depend.refobjid = ANY($9)) IS NOT FALSE THEN (pg_depend.deptype = $10) IS TRUE ELSE false END) > 0, -- [ 5] MISS
  count(*) FILTER (WHERE CASE WHEN (pg_depend.refobjid = ANY($11)) IS NOT FALSE THEN (pg_depend.deptype = $12) IS FALSE ELSE false END) > 0, -- [ 6] MISS
  count(*) FILTER (WHERE CASE WHEN (pg_depend.refobjid = ANY($13) AND pg_depend.deptype = $14) IS NOT FALSE THEN (view_cls.relkind = ANY($15)) IS TRUE ELSE false END) > 0, -- [ 7] MISS
  count(*) FILTER (WHERE CASE WHEN (pg_depend.refobjid = ANY($16) AND pg_depend.deptype = $17) IS NOT FALSE THEN (view_cls.relkind = ANY($18)) IS FALSE ELSE false END) > 0 -- [ 8] MISS
]
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid;

-- ══ query 22 · python/pgdorm/migrate/_catalog/_from_pg.py:457 (_introspect_target_schemas) ══
-- coverage: 2/2 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_type.oid, pg_namespace.nspname
--   FROM pg_catalog.pg_type
--   JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname <> $1
--
-- branches (2 total):
--   [ 1] [HIT  3x] where_predicate:true  — pg_namespace.nspname <> $1
--   [ 2] [HIT  3x] where_predicate:false — pg_namespace.nspname <> $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_namespace.nspname <> $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname <> $2) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_type
JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid;

-- ══ query 23 · python/pgdorm/migrate/_catalog/_from_pg.py:463 (_introspect_target_schemas) ══
-- coverage: 0/2 branches (0.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT polrelid, polname
--   FROM pg_catalog.pg_policy
--   WHERE polrelid = ANY($1)
--   ORDER BY polname ASC
--
-- branches (2 total):
--   [ 1] [MISS 0x] where_predicate:true  — polrelid = ANY($1)  (never evaluated)
--   [ 2] [MISS 0x] where_predicate:false — polrelid = ANY($1)  (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (polrelid = ANY($1)) IS TRUE) > 0, -- [ 1] MISS
  count(*) FILTER (WHERE (polrelid = ANY($2)) IS FALSE) > 0 -- [ 2] MISS
]
FROM pg_catalog.pg_policy;

-- ══ query 24 · python/pgdorm/migrate/_catalog/_from_pg.py:469 (_introspect_target_schemas) ══
-- coverage: 6/6 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT tgrelid, tgname, pg_catalog.pg_get_triggerdef(oid)
--   FROM pg_catalog.pg_trigger
--   WHERE tgrelid = ANY($1) AND tgisinternal = $2
--   ORDER BY tgrelid ASC, tgname ASC
--
-- branches (6 total):
--   [ 1] [HIT  3x] where_clause:kept         — tgrelid = ANY($1) AND tgisinternal = $2
--   [ 2] [HIT  3x] where_clause:filtered_out — tgrelid = ANY($1) AND tgisinternal = $2
--   [ 3] [HIT  3x] where_predicate:true      — tgrelid = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — tgrelid = ANY($1)
--   [ 5] [HIT  3x] where_predicate:true      — tgisinternal = $1
--   [ 6] [HIT  3x] where_predicate:false     — tgisinternal = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (tgrelid = ANY($1) AND tgisinternal = $2) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (tgrelid = ANY($3) AND tgisinternal = $4) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (tgrelid = ANY($5)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (tgrelid = ANY($6)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (tgrelid = ANY($7)) IS NOT FALSE THEN (tgisinternal = $8) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (tgrelid = ANY($9)) IS NOT FALSE THEN (tgisinternal = $10) IS FALSE ELSE false END) > 0 -- [ 6] HIT
]
FROM pg_catalog.pg_trigger;

-- ══ query 25 · python/pgdorm/migrate/_catalog/_from_pg.py:483 (_introspect_target_schemas) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT loyalty_tier_type_id, code
--   FROM core.loyalty_tier_type
--   ORDER BY loyalty_tier_type_id ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 26 · python/pgdorm/migrate/_catalog/_from_pg.py:483 (_introspect_target_schemas) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT booking_status_type_id, code
--   FROM core.booking_status_type
--   ORDER BY booking_status_type_id ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 27 · python/pgdorm/migrate/_catalog/_from_pg.py:483 (_introspect_target_schemas) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT species_type_id, code
--   FROM core.species_type
--   ORDER BY species_type_id ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 28 · python/pgdorm/migrate/_catalog/_from_pg.py:483 (_introspect_target_schemas) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT booking_channel_type_id, code
--   FROM core.booking_channel_type
--   ORDER BY booking_channel_type_id ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 29 · python/pgdorm/migrate/_catalog/_from_pg.py:483 (_introspect_target_schemas) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT room_category_type_id, code
--   FROM core.room_category_type
--   ORDER BY room_category_type_id ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 30 · python/pgdorm/migrate/_exec/_ledger.py:129 (read_ledger) ══
-- coverage: 2/6 branches (33.3%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--   FROM _pgdorm.migration
--   WHERE target_schema = $1 AND migration_status_type_id = $2
--   ORDER BY migration_id ASC
--
-- branches (6 total):
--   [ 1] [MISS 0x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = $2  (always filtered_out)
--   [ 2] [HIT  1x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = $2
--   [ 3] [MISS 0x] where_predicate:true      — target_schema = $1                                    (always false)
--   [ 4] [HIT  1x] where_predicate:false     — target_schema = $1
--   [ 5] [MISS 0x] where_predicate:true      — migration_status_type_id = $1                         (never evaluated)
--   [ 6] [MISS 0x] where_predicate:false     — migration_status_type_id = $1                         (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2) IS TRUE) > 0, -- [ 1] MISS
  count(*) FILTER (WHERE (target_schema = $3 AND migration_status_type_id = $4) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (target_schema = $5) IS TRUE) > 0, -- [ 3] MISS
  count(*) FILTER (WHERE (target_schema = $6) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $7) IS NOT FALSE THEN (migration_status_type_id = $8) IS TRUE ELSE false END) > 0, -- [ 5] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $9) IS NOT FALSE THEN (migration_status_type_id = $10) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM _pgdorm.migration;

-- ══ query 31 · python/pgdorm/migrate/_exec/_ledger.py:129 (read_ledger) ══
-- coverage: 5/6 branches (83.3%) · 2 execs · timing: read_only
--
-- application SQL:
--   SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--   FROM _pgdorm.migration
--   WHERE target_schema = $1 AND migration_status_type_id = ANY($2)
--   ORDER BY migration_id ASC
--
-- branches (6 total):
--   [ 1] [HIT  2x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = ANY($2)
--   [ 2] [HIT  2x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = ANY($2)
--   [ 3] [HIT  2x] where_predicate:true      — target_schema = $1
--   [ 4] [HIT  2x] where_predicate:false     — target_schema = $1
--   [ 5] [HIT  2x] where_predicate:true      — migration_status_type_id = ANY($1)
--   [ 6] [MISS 0x] where_predicate:false     — migration_status_type_id = ANY($1)                         (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = ANY($2)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (target_schema = $3 AND migration_status_type_id = ANY($4)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (target_schema = $5) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (target_schema = $6) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $7) IS NOT FALSE THEN (migration_status_type_id = ANY($8)) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $9) IS NOT FALSE THEN (migration_status_type_id = ANY($10)) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM _pgdorm.migration;

-- ══ query 32 · python/pgdorm/migrate/_exec/_ledger.py:230 (acquire_running) ══
-- coverage: 5/11 branches (45.5%) · 2 execs · timing: before_main
--
-- application SQL:
--   UPDATE _pgdorm.migration
--   SET
--     migration_status_type_id = $1,
--     finished_at = $2,
--     error_detail = $3
--   WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6
--
-- branches (11 total):
--   [ 1] [MISS 0x] dml_match:non_zero_rows   — UPDATE migration                                                                (always zero_rows)
--   [ 2] [HIT  2x] dml_match:zero_rows       — UPDATE migration
--   [ 3] [MISS 0x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < $3  (always filtered_out)
--   [ 4] [HIT  2x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < $3
--   [ 5] [HIT  2x] where_predicate:true      — target_schema = $1
--   [ 6] [HIT  2x] where_predicate:false     — target_schema = $1
--   [ 7] [MISS 0x] where_predicate:true      — migration_status_type_id = $1                                                   (always false)
--   [ 8] [HIT  2x] where_predicate:false     — migration_status_type_id = $1
--   [ 9] [MISS 0x] where_predicate:true      — lease_expires_at < $1                                                           (never evaluated)
--   [10] [MISS 0x] where_predicate:false     — lease_expires_at < $1                                                           (never evaluated)
--   [11] [MISS 0x] where_predicate:unknown   — lease_expires_at < $1                                                           (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < $3) IS TRUE) > 0, -- [ 3] MISS
  count(*) FILTER (WHERE (target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6) IS NOT TRUE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE (target_schema = $7) IS TRUE) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE (target_schema = $8) IS FALSE) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $9) IS NOT FALSE THEN (migration_status_type_id = $10) IS TRUE ELSE false END) > 0, -- [ 7] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $11) IS NOT FALSE THEN (migration_status_type_id = $12) IS FALSE ELSE false END) > 0, -- [ 8] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $13 AND migration_status_type_id = $14) IS NOT FALSE THEN (lease_expires_at < $15) IS TRUE ELSE false END) > 0, -- [ 9] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $16 AND migration_status_type_id = $17) IS NOT FALSE THEN (lease_expires_at < $18) IS FALSE ELSE false END) > 0, -- [10] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $19 AND migration_status_type_id = $20) IS NOT FALSE THEN (lease_expires_at < $21) IS NULL ELSE false END) > 0 -- [11] MISS
]
FROM _pgdorm.migration;

-- ══ query 33 · python/pgdorm/migrate/_exec/_ledger.py:231 (acquire_running) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO _pgdorm.migration (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
--   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
--   RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 34 · python/pgdorm/migrate/_exec/_ledger.py:232 (acquire_running) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
--   VALUES (currval(pg_get_serial_sequence('_pgdorm.migration', 'migration_id')), $1, $2, $3, $4)
--
-- SKIP: unprobeable (volatile_function:currval, ack: uses currval() chained to preceding pipelined migration INSERT in 1 RTT) — excluded from coverable denominator

-- ══ query 35 · python/pgdorm/migrate/_exec/_ledger.py:331 (complete_migration) ══
-- coverage: 3/4 branches (75.0%) · 1 exec · timing: before_main
--
-- application SQL:
--   UPDATE _pgdorm.migration
--   SET
--     migration_status_type_id = $1,
--     schema_snapshot = $2,
--     after_snapshot_hash = $3,
--     locked_by = $4,
--     lease_expires_at = $5,
--     finished_at = $6,
--     duration_ms = $7
--   WHERE migration_id = $8
--   RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--
-- branches (4 total):
--   [ 1] [HIT  1x] dml_match:non_zero_rows — UPDATE migration
--   [ 2] [MISS 0x] dml_match:zero_rows     — UPDATE migration   (always non_zero_rows)
--   [ 3] [HIT  1x] where_predicate:true    — migration_id = $1
--   [ 4] [HIT  1x] where_predicate:false   — migration_id = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (migration_id = $1) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (migration_id = $2) IS FALSE) > 0 -- [ 4] HIT
]
FROM _pgdorm.migration;

-- ══ query 36 · python/pgdorm/migrate/_exec/_ledger.py:332 (complete_migration) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
--   VALUES ($1, $2, $3, $4, $5)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 37 · python/pgdorm/migrate/_exec/_ledger.py:407 (begin_rollback) ══
-- coverage: 12/18 branches (66.7%) · 1 exec · timing: before_main
--
-- application SQL:
--   UPDATE _pgdorm.migration
--   SET
--     migration_status_type_id = $1,
--     locked_by = $2,
--     lease_expires_at = $3
--   WHERE migration_id = $4 AND migration_status_type_id = $5 AND NOT EXISTS (
--     SELECT 1
--     FROM _pgdorm.migration AS newer
--     WHERE newer.target_schema = $6 AND newer.migration_status_type_id = $7 AND newer.migration_id > $8
--   )
--   RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--
-- branches (18 total):
--   [ 1] [HIT  1x] dml_match:non_zero_rows   — UPDATE migration
--   [ 2] [MISS 0x] dml_match:zero_rows       — UPDATE migration                                                                                                                                                                                                          (always non_zero_rows)
--   [ 3] [HIT  1x] where_clause:kept         — migration_id = $1 AND migration_status_type_id = $2 AND NOT EXISTS (
  SELECT 1
  FROM _pgdorm.migration AS newer
  WHERE newer.target_schema = $3 AND newer.migration_status_type_id = $4 AND newer.migration_id > $5
)
--   [ 4] [HIT  1x] where_clause:filtered_out — migration_id = $1 AND migration_status_type_id = $2 AND NOT EXISTS (
  SELECT 1
  FROM _pgdorm.migration AS newer
  WHERE newer.target_schema = $3 AND newer.migration_status_type_id = $4 AND newer.migration_id > $5
)
--   [ 5] [HIT  1x] where_predicate:true      — migration_id = $1
--   [ 6] [HIT  1x] where_predicate:false     — migration_id = $1
--   [ 7] [HIT  1x] where_predicate:true      — migration_status_type_id = $1
--   [ 8] [MISS 0x] where_predicate:false     — migration_status_type_id = $1                                                                                                                                                                                             (always true)
--   [ 9] [HIT  1x] where_predicate:true      — NOT EXISTS (
  SELECT 1
  FROM _pgdorm.migration AS newer
  WHERE newer.target_schema = $1 AND newer.migration_status_type_id = $2 AND newer.migration_id > $3
)
--   [10] [MISS 0x] where_predicate:false     — NOT EXISTS (
  SELECT 1
  FROM _pgdorm.migration AS newer
  WHERE newer.target_schema = $1 AND newer.migration_status_type_id = $2 AND newer.migration_id > $3
)                                                          (always true)
--   [11] [MISS 0x] where_clause:kept         — newer.target_schema = $1 AND newer.migration_status_type_id = $2 AND newer.migration_id > $3                                                                                                                              (always filtered_out)
--   [12] [HIT  1x] where_clause:filtered_out — newer.target_schema = $1 AND newer.migration_status_type_id = $2 AND newer.migration_id > $3
--   [13] [HIT  1x] where_predicate:true      — newer.target_schema = $1
--   [14] [HIT  1x] where_predicate:false     — newer.target_schema = $1
--   [15] [HIT  1x] where_predicate:true      — newer.migration_status_type_id = $1
--   [16] [MISS 0x] where_predicate:false     — newer.migration_status_type_id = $1                                                                                                                                                                                       (always true)
--   [17] [MISS 0x] where_predicate:true      — newer.migration_id > $1                                                                                                                                                                                                   (always false)
--   [18] [HIT  1x] where_predicate:false     — newer.migration_id > $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (migration_id = $1 AND migration_status_type_id = $2 AND NOT EXISTS ( -- [ 3] HIT
    SELECT 1
    FROM _pgdorm.migration AS newer
    WHERE newer.target_schema = $3 AND newer.migration_status_type_id = $4 AND newer.migration_id > $5
  )) IS TRUE) > 0,
    count(*) FILTER (WHERE (migration_id = $6 AND migration_status_type_id = $7 AND NOT EXISTS ( -- [ 4] HIT
    SELECT 1
    FROM _pgdorm.migration AS newer
    WHERE newer.target_schema = $8 AND newer.migration_status_type_id = $9 AND newer.migration_id > $10
  )) IS NOT TRUE) > 0,
    count(*) FILTER (WHERE (migration_id = $11) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (migration_id = $12) IS FALSE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE CASE WHEN (migration_id = $13) IS NOT FALSE THEN (migration_status_type_id = $14) IS TRUE ELSE false END) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE CASE WHEN (migration_id = $15) IS NOT FALSE THEN (migration_status_type_id = $16) IS FALSE ELSE false END) > 0, -- [ 8] MISS
    count(*) FILTER (WHERE CASE WHEN (migration_id = $17 AND migration_status_type_id = $18) IS NOT FALSE THEN (NOT EXISTS ( -- [ 9] HIT
    SELECT 1
    FROM _pgdorm.migration AS newer
    WHERE newer.target_schema = $19 AND newer.migration_status_type_id = $20 AND newer.migration_id > $21
  )) IS TRUE ELSE false END) > 0,
    count(*) FILTER (WHERE CASE WHEN (migration_id = $22 AND migration_status_type_id = $23) IS NOT FALSE THEN (NOT EXISTS ( -- [10] MISS
    SELECT 1
    FROM _pgdorm.migration AS newer
    WHERE newer.target_schema = $24 AND newer.migration_status_type_id = $25 AND newer.migration_id > $26
  )) IS FALSE ELSE false END) > 0
  ] AS b, ARRAY[
    count(*) FILTER (WHERE (migration_id = $27 AND migration_status_type_id = $28) IS NOT FALSE) > 0 -- [11] MISS
  ] AS g
  FROM _pgdorm.migration
),
_cov_p1 AS (
  SELECT CASE WHEN _cov_p0.g[1] THEN (
    SELECT ARRAY[
      count(*) FILTER (WHERE (newer.target_schema = $29 AND newer.migration_status_type_id = $30 AND newer.migration_id > $31) IS TRUE) > 0, -- [12] HIT
      count(*) FILTER (WHERE (newer.target_schema = $32 AND newer.migration_status_type_id = $33 AND newer.migration_id > $34) IS NOT TRUE) > 0, -- [13] HIT
      count(*) FILTER (WHERE (newer.target_schema = $35) IS TRUE) > 0, -- [14] HIT
      count(*) FILTER (WHERE (newer.target_schema = $36) IS FALSE) > 0, -- [15] HIT
      count(*) FILTER (WHERE CASE WHEN (newer.target_schema = $37) IS NOT FALSE THEN (newer.migration_status_type_id = $38) IS TRUE ELSE false END) > 0, -- [16] MISS
      count(*) FILTER (WHERE CASE WHEN (newer.target_schema = $39) IS NOT FALSE THEN (newer.migration_status_type_id = $40) IS FALSE ELSE false END) > 0, -- [17] MISS
      count(*) FILTER (WHERE CASE WHEN (newer.target_schema = $41 AND newer.migration_status_type_id = $42) IS NOT FALSE THEN (newer.migration_id > $43) IS TRUE ELSE false END) > 0, -- [18] HIT
      count(*) FILTER (WHERE CASE WHEN (newer.target_schema = $44 AND newer.migration_status_type_id = $45) IS NOT FALSE THEN (newer.migration_id > $46) IS FALSE ELSE false END) > 0
    ]
    FROM _pgdorm.migration AS newer
  ) ELSE array_fill(false, ARRAY[8]) END AS b
  FROM _cov_p0
)
SELECT _cov_p0.b || _cov_p1.b
FROM _cov_p0, _cov_p1;

-- ══ query 38 · python/pgdorm/migrate/_exec/_ledger.py:466 (complete_rollback_in_tx) ══
-- coverage: 3/4 branches (75.0%) · 1 exec · timing: before_main
--
-- application SQL:
--   UPDATE _pgdorm.migration
--   SET
--     migration_status_type_id = $1,
--     locked_by = $2,
--     lease_expires_at = $3,
--     finished_at = $4,
--     duration_ms = $5,
--     error_detail = $6
--   WHERE migration_id = $7
--   RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--
-- branches (4 total):
--   [ 1] [HIT  1x] dml_match:non_zero_rows — UPDATE migration
--   [ 2] [MISS 0x] dml_match:zero_rows     — UPDATE migration   (always non_zero_rows)
--   [ 3] [HIT  1x] where_predicate:true    — migration_id = $1
--   [ 4] [HIT  1x] where_predicate:false   — migration_id = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (migration_id = $1) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (migration_id = $2) IS FALSE) > 0 -- [ 4] HIT
]
FROM _pgdorm.migration;

-- ══ query 39 · python/pgdorm/migrate/_exec/_ledger.py:555 (record_baseline) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO _pgdorm.migration (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
--   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 40 · python/pgdorm/migrate/_exec/_ledger.py:556 (record_baseline) ══
-- coverage: 6/8 branches (75.0%) · 1 exec · timing: before_main
--
-- application SQL:
--   UPDATE _pgdorm.migration
--   SET migration_status_type_id = $1
--   WHERE target_schema = $2 AND migration_status_type_id = $3
--   RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--
-- branches (8 total):
--   [ 1] [HIT  1x] dml_match:non_zero_rows   — UPDATE migration
--   [ 2] [MISS 0x] dml_match:zero_rows       — UPDATE migration                                      (always non_zero_rows)
--   [ 3] [HIT  1x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = $2
--   [ 4] [HIT  1x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = $2
--   [ 5] [HIT  1x] where_predicate:true      — target_schema = $1
--   [ 6] [HIT  1x] where_predicate:false     — target_schema = $1
--   [ 7] [HIT  1x] where_predicate:true      — migration_status_type_id = $1
--   [ 8] [MISS 0x] where_predicate:false     — migration_status_type_id = $1                         (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (target_schema = $3 AND migration_status_type_id = $4) IS NOT TRUE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE (target_schema = $5) IS TRUE) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE (target_schema = $6) IS FALSE) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $7) IS NOT FALSE THEN (migration_status_type_id = $8) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $9) IS NOT FALSE THEN (migration_status_type_id = $10) IS FALSE ELSE false END) > 0 -- [ 8] MISS
]
FROM _pgdorm.migration;
```

</details>
<!-- /dorm:probes -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Operational Doctor & Types](operational_doctor_and_types.md) | [Assimilation →](../assimilation/index.md) |
<!-- /dorm:nav -->

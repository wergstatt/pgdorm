# Structural SQL AST Branch Coverage

100% Python branch coverage still leaves every `WHERE`, `CASE WHEN`, `LEFT JOIN`, and `ON CONFLICT` branch inside PostgreSQL unmeasured. Because `pgdorm` compiles every query from a closed typed AST with zero raw SQL, `pytest --pgdorm-sql-cov` enumerates every SQL branch statically and proves which ones PostgreSQL actually executed — down to the exact Python file and line.

*Prefer a narrative walkthrough? See [Chapter 20 — Testing Your App](../story/20_testing_your_app.md) in **The Elephant Dormitory**.*

---

## The blind spot in 100% Python coverage

Standard coverage tools (`coverage.py`, `pytest-cov`) stop at the database driver boundary. A single Python line:

- `pgd.select(Guest).where((Guest.country == "PT") | (Guest.peanut_points >= 50))`
- `pgd.case((Guest.peanut_points >= 50, pgd.lit("vip")), else_=pgd.lit("standard"))`
- `pgd.insert(Guest).values(rows).on_conflict_do_update(Guest.email, by_name=True)`

counts as **100% covered in Python** the moment it executes once — even if the `else_` arm never matched, the `LEFT JOIN` never saw an unmatched row, the `UPDATE` never hit 0 rows, or `ON CONFLICT` never actually conflicted in PostgreSQL.

Run your existing test suite with one flag and `pgdorm` exposes every untested SQL branch:

```bash
pytest --pgdorm-sql-cov --pgdorm-sql-cov-fail-under=90
```

```text
------------------------ pgdorm SQL branch coverage ------------------------
pgdorm SQL Branch Coverage
  myapp/guests.py:42 (list_guests) [desk.guest_branch_summary]: 10/13 (76.9%) [4 execs]
    MISS where_predicate:unknown — country = $1 (predicate `country = $1` is UNKNOWN (NULL))
    MISS case_arm:when[0] — peanut_points >= $1 (CASE WHEN[0] `peanut_points >= $1` taken)
    MISS nullif_outcome:equal — nullif(country, $1) (`nullif(country, $1)` arguments equal (returns NULL))
  myapp/rooms.py:19 (list_dorm_rooms): 1/2 (50.0%) [2 execs]
    MISS join_match:unmatched — LEFT JOIN room (LEFT JOIN `room` unmatched (NULL right side))
  myapp/billing.py:88 (upsert_guests): 7/7 (100.0%) [3 execs]

Unprobeable queries (1):
  SKIP myapp/audit.py:31 (archive_and_prune) — writable_cte
TOTAL: 18/22 branches (81.8%) across 6 queries (1 branchless, 1 unprobeable, 0 probe errors)
FAIL: SQL branch coverage 81.82% (18/22) is below --pgdorm-sql-cov-fail-under=90.0%.
```

---

## Why you can trust it

`pgdorm`'s coverage engine is built for **zero false positives** and **zero noise**:

- **Zero overhead in production**: Off by default — when inactive, queries run on the unmodified hot path.
- **No impossible branches**: `NOT NULL` columns from your `pgd.Table` schema never emit dead `NULL` (`UNKNOWN`) branches, and short-circuit barriers prevent division-by-zero traps (like `denom <> 0 AND total / denom > 5`).
- **Invisible to your app and tests**: Shadow probes run unnamed inside a self-healing `SAVEPOINT _pgdorm_cov` in the same 1-RTT pipeline, completely hidden from `pool.trace()`, `TelemetryHook`, prepared-statement caches, and `pg_stat_statements`. Works identically with `ReadPool`, `pytest-xdist` parallel workers, and PgBouncer transaction pooling.
- **Honest about limits**: Volatile functions (`uuidv7()`, `random()`, `nextval()`), writable CTEs, and `FOR UPDATE SKIP LOCKED` are never double-executed and never faked as covered. They are reported explicitly and can be acknowledged with `.allow_unprobeable(reason="...")` (or enforced in CI with `--pgdorm-sql-cov-fail-on-unprobeable`).

---

## Quickstart & CI

The pytest plugin is built into `pgdorm` — no extra packages needed. Pin defaults in `pyproject.toml`:

```toml title="pyproject.toml"
[tool.pytest.ini_options]
addopts = [
  "--pgdorm-sql-cov",
  "--pgdorm-sql-cov-source=myapp",
  "--pgdorm-sql-cov-fail-under=90",
  "--pgdorm-sql-cov-report=term-missing",
  "--pgdorm-sql-cov-report=json:artifacts/sql-cov.json",
]
```

Built-in exports work out of the box with IDEs, CI dashboards, and coding agents:

- **Terminal (`term`, `term-missing`)** — pinpoints every missed SQL branch with its exact Python callsite.
- **JSON (`json:<path>`)** — merges cleanly across `pytest-xdist` workers and multi-job CI matrices (`SqlCoverageReport.merge_json_files(...)`), and feeds regression gates (`--pgdorm-sql-cov-baseline`) or agentic fix loops.
- **LCOV (`lcov:<path>`)** — yellow partial-branch gutters in VS Code *Coverage Gutters* and Codecov.
- **Cobertura (`cobertura:<path>`) & GitLab Code Quality (`codequality:<path>`)** — inline MR annotations highlighting missed SQL branches even when Python line coverage is 100% green.

> [!TIP]
> **Beyond queries:** `pgdorm` also tracks unexecuted `pgd.prepare(...)` queries (`discover_queries()`), schema-side `Check`/`Exclude`/`Generated` constraints, and Row-Level Security policies (`assert_rls_coverage()`). See the [Typing & Testing Reference](../reference/typing-and-testing.md#sql_coverage) for every CLI flag, pytest marker, and Python API.

---

## Programmatic `sql_coverage()` in action

Use `sql_coverage()` (or the `sql_cov` pytest fixture) to inspect `SqlCoverageReport` directly — without disturbing `pool.trace()` round-trip assertions:

<!-- dorm:code sql_branch_coverage#prove_where_and_case_branches -->
```python title="examples/sql_branch_coverage.py · prove_where_and_case_branches" hl_lines="47"
async def prove_where_and_case_branches(pool: pgd.Pool) -> SqlCoverageReport:
    # Measure WHERE, CASE, COALESCE, NULLIF, and LEFT JOIN branches without altering pool.trace().
    tier = pgd.case(
        (Guest.peanut_points >= 50, pgd.lit("vip")),
        else_=pgd.lit("standard"),
    )
    guest_summary = (
        pgd.select(Guest)
        .columns(
            Guest.guest_id,
            tier,
            pgd.fn.coalesce(Guest.phone, pgd.lit("no-phone")),
            pgd.fn.nullif(Guest.country, pgd.lit("PT")),
        )
        .where((Guest.country == "PT") | (Guest.peanut_points >= 0))
        .order_by(Guest.guest_id.asc())
        .tag("desk.guest_branch_summary")
    )
    room_coverage_q = (
        pgd.select(Dormitory)
        .left_join(Room)
        .columns(Dormitory.code, Room.number)
        .order_by(Dormitory.dormitory_id.asc())
    )

    with sql_coverage() as cov:
        assert isinstance(cov, SqlCoverageRecorder)
        async with pool.trace() as tr:
            rows = await pool.all(guest_summary)
        assert tr.rtts == 1
        assert tr.statement_count == 1
        await pool.all(room_coverage_q)

    report = cov.report()
    first_query: SqlQueryCoverage = report.queries[0]
    first_branch: SqlBranch = first_query.branches[0]
    first_callsite: SqlCallsite = first_query.callsites[0]
    kinds = {b.kind for q in report.queries for b in q.branches}
    assert SqlBranchKind.CASE_ARM in kinds
    assert SqlBranchKind.JOIN_MATCH in kinds
    assert first_branch.branch_id
    assert first_callsite.function == "prove_where_and_case_branches"
    print(
        f"read queries={len(report.queries)}, rows={len(rows)}, "
        f"rtts={tr.rtts}, probe_errors={len(report.probe_error_queries)}"
    )
    # => read queries=2, rows=3, rtts=1, probe_errors=0
    return report
```
<!-- /dorm:code -->

### Writes, `ON CONFLICT`, pipelines, and `ReadPool`

Write statements (`UPDATE`, `DELETE`, `INSERT ... ON CONFLICT`, `MERGE`) probe the exact pre-mutation snapshot inside the same 1-RTT pipeline:

<!-- dorm:code sql_branch_coverage#prove_dml_upsert_and_read_pool -->
```python title="examples/sql_branch_coverage.py · prove_dml_upsert_and_read_pool" hl_lines="53"
async def prove_dml_upsert_and_read_pool(pool: pgd.Pool) -> SqlCoverageReport:
    # Probe UPDATE (0-row + matched), ON CONFLICT (inserted + conflicted), and ReadPool in 1 RTT.
    ro = pool.read_only()
    with sql_coverage() as cov:
        async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            h_hit = pipe.add(
                pgd.update(Guest)
                .set(peanut_points=Guest.peanut_points + 10)
                .where(Guest.email == "jumbo@savanna.org")
                .returning(Guest.guest_id)
            )
            h_miss = pipe.add(
                pgd.update(Guest)
                .set(peanut_points=Guest.peanut_points + 10)
                .where(Guest.email == "nobody@savanna.org")
                .returning(Guest.guest_id)
            )
        assert tr.rtts == 1
        assert len(h_hit.all()) == 1
        assert h_miss.all() == []

        upsert_batch = [
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                species_type_id=Species.SAVANNA,
                country="KE",
                peanut_points=75,
            ),
            Guest(
                email="nala@okavango.org",
                first_name="Nala",
                last_name="Delta",
                species_type_id=Species.SAVANNA,
                country="BW",
                peanut_points=10,
            ),
        ]
        await pool.all(
            pgd.insert(Guest)
            .values(upsert_batch)
            .on_conflict_do_update(Guest.email, by_name=True)
            .returning(Guest.email)
        )
        await ro.one(pgd.select(Guest).where(Guest.email == "nala@okavango.org"))

    report = cov.report()
    dml_kinds = {b.kind for q in report.queries for b in q.covered_branches}
    assert SqlBranchKind.DML_MATCH in dml_kinds
    assert SqlBranchKind.ON_CONFLICT_OUTCOME in dml_kinds
    print(f"dml+read covered={report.covered_branches}/{report.total_branches} in {tr.rtts} RTT")
    # => dml+read covered=8/8 in 1 RTT
    return report
```
<!-- /dorm:code -->

---

## Live wire & probe proof

Expand the captured PostgreSQL transcripts below: the application wire trace stays completely clean while every compiled shadow probe runs live inside PostgreSQL.

<!-- dorm:wire sql_branch_coverage -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 10 statements in 5 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT guest_id, CASE WHEN peanut_points >= $1 THEN $2 ELSE $3 END, coalesce(phone, $4), nullif(country, $5)
FROM desk.guest
WHERE country = $6 OR peanut_points >= $7
ORDER BY guest_id ASC
/* op:desk.guest_branch_summary */;
-- → 3 rows

-- ── round trip 2 ──
SELECT dormitory.code, room.number
FROM core.dormitory
LEFT JOIN ops.room USING (dormitory_id)
ORDER BY dormitory.dormitory_id ASC;
-- → 12 rows

-- ── round trip 3 · 4 statements pipelined ──
BEGIN;
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE email = $2
RETURNING guest_id;
-- → 1 row
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE email = $2
RETURNING guest_id;
COMMIT;

-- ── round trip 4 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11, u.c12, u.c13
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, ord)
ORDER BY u.ord
ON CONFLICT (email) DO UPDATE SET
  first_name = EXCLUDED.first_name,
  last_name = EXCLUDED.last_name,
  species_type_id = EXCLUDED.species_type_id,
  country = EXCLUDED.country,
  peanut_points = EXCLUDED.peanut_points
RETURNING email;
-- → 2 rows

-- ── round trip 5 · 3 statements pipelined ──
BEGIN READ ONLY;
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1;
-- → 1 row
COMMIT;
```

</details>
<!-- /dorm:wire -->

<!-- dorm:probes sql_branch_coverage -->
<details class="wire" markdown="1">
<summary>🔬 Compiled SQL coverage probes: 15/23 branches (65.2%) across 5 queries (captured live on PostgreSQL)</summary>

```sql
-- ══ query 1 · examples/sql_branch_coverage.py:54 (prove_where_and_case_branches) [desk.guest_branch_summary] ══
-- coverage: 6/13 branches (46.2%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT guest_id, CASE WHEN peanut_points >= $1 THEN $2 ELSE $3 END, coalesce(phone, $4), nullif(country, $5)
--   FROM desk.guest
--   WHERE country = $6 OR peanut_points >= $7
--   ORDER BY guest_id ASC
--   /* op:desk.guest_branch_summary */
--
-- branches (13 total):
--   [ 1] [HIT  1x] where_clause:kept         — country = $1 OR peanut_points >= $2
--   [ 2] [MISS 0x] where_clause:filtered_out — country = $1 OR peanut_points >= $2  (always kept)
--   [ 3] [MISS 0x] where_predicate:true      — country = $1                         (always false)
--   [ 4] [HIT  1x] where_predicate:false     — country = $1
--   [ 5] [MISS 0x] where_predicate:unknown   — country = $1                         (always false)
--   [ 6] [HIT  1x] where_predicate:true      — peanut_points >= $1
--   [ 7] [MISS 0x] where_predicate:false     — peanut_points >= $1                  (always true)
--   [ 8] [MISS 0x] case_arm:when[0]          — peanut_points >= $1                  (always else)
--   [ 9] [HIT  1x] case_arm:else             — ELSE $1
--   [10] [MISS 0x] coalesce_arg:arg[0]       — phone                                (always arg[1])
--   [11] [HIT  1x] coalesce_arg:arg[1]       — $1
--   [12] [MISS 0x] nullif_outcome:equal      — nullif(country, $1)                  (always not_equal)
--   [13] [HIT  1x] nullif_outcome:not_equal  — nullif(country, $1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (country = $1 OR peanut_points >= $2) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (country = $1 OR peanut_points >= $2) IS NOT TRUE) > 0, -- [ 2] MISS
  count(*) FILTER (WHERE (country = $3) IS TRUE) > 0, -- [ 3] MISS
  count(*) FILTER (WHERE (country = $3) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE (country = $3) IS NULL) > 0, -- [ 5] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $4) IS NOT TRUE THEN (peanut_points >= $5) IS TRUE ELSE false END) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (country = $4) IS NOT TRUE THEN (peanut_points >= $5) IS FALSE ELSE false END) > 0, -- [ 7] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $6 OR peanut_points >= $7) IS TRUE THEN (peanut_points >= $8) IS TRUE ELSE false END) > 0, -- [ 8] MISS
  count(*) FILTER (WHERE CASE WHEN ((country = $6 OR peanut_points >= $7) IS TRUE) AND ((peanut_points >= $8) IS NOT TRUE) THEN true ELSE false END) > 0, -- [ 9] HIT
  count(*) FILTER (WHERE CASE WHEN (country = $6 OR peanut_points >= $7) IS TRUE THEN (phone) IS NOT NULL ELSE false END) > 0, -- [10] MISS
  count(*) FILTER (WHERE CASE WHEN ((country = $6 OR peanut_points >= $7) IS TRUE) AND ((phone) IS NULL) THEN ($9) IS NOT NULL ELSE false END) > 0, -- [11] HIT
  count(*) FILTER (WHERE CASE WHEN (country = $6 OR peanut_points >= $7) IS TRUE THEN ((country) = ($10)) IS TRUE ELSE false END) > 0, -- [12] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $6 OR peanut_points >= $7) IS TRUE THEN ((country) = ($10)) IS NOT TRUE ELSE false END) > 0 -- [13] HIT
]
FROM desk.guest;

-- ══ query 2 · examples/sql_branch_coverage.py:57 (prove_where_and_case_branches) ══
-- coverage: 1/2 branches (50.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT dormitory.code, room.number
--   FROM core.dormitory
--   LEFT JOIN ops.room USING (dormitory_id)
--   ORDER BY dormitory.dormitory_id ASC
--
-- branches (2 total):
--   [ 1] [HIT  1x] join_match:matched   — LEFT JOIN room
--   [ 2] [MISS 0x] join_match:unmatched — LEFT JOIN room  (always matched)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE room.room_id IS NOT NULL) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE room.room_id IS NULL) > 0 -- [ 2] MISS
]
FROM core.dormitory
LEFT JOIN ops.room USING (dormitory_id);

-- ══ query 3 · examples/sql_branch_coverage.py:80 (prove_dml_upsert_and_read_pool) ══
-- coverage: 4/4 branches (100.0%) · 2 execs · timing: before_main
--
-- application SQL:
--   UPDATE desk.guest
--   SET peanut_points = peanut_points + $1
--   WHERE email = $2
--   RETURNING guest_id
--
-- branches (4 total):
--   [ 1] [HIT  1x] dml_match:non_zero_rows — UPDATE guest
--   [ 2] [HIT  1x] dml_match:zero_rows     — UPDATE guest
--   [ 3] [HIT  1x] where_predicate:true    — email = $1
--   [ 4] [HIT  2x] where_predicate:false   — email = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (email = $1) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (email = $1) IS FALSE) > 0 -- [ 4] HIT
]
FROM desk.guest;

-- ══ query 4 · examples/sql_branch_coverage.py:115 (prove_dml_upsert_and_read_pool) ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: before_main
--
-- application SQL:
--   INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
--   SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11, u.c12, u.c13
--   FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, ord)
--   ORDER BY u.ord
--   ON CONFLICT (email) DO UPDATE SET
--     first_name = EXCLUDED.first_name,
--     last_name = EXCLUDED.last_name,
--     species_type_id = EXCLUDED.species_type_id,
--     country = EXCLUDED.country,
--     peanut_points = EXCLUDED.peanut_points
--   RETURNING email
--
-- branches (2 total):
--   [ 1] [HIT  1x] on_conflict_outcome:inserted   — ON CONFLICT (email)
--   [ 2] [HIT  1x] on_conflict_outcome:conflicted — ON CONFLICT (email)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_msrc_0 AS (
  SELECT u.email, u.first_name, u.last_name, u.species_type_id, u.phone, u.country, u.birth_date, u.loyalty_tier_type_id, u.peanut_points, u.reinforced_floor, u.extra_peanuts, u.mud_bath_access, u.pillow, u.marketing_opt_in, u._cov_ord
  FROM unnest($1::text[], $2::text[], $3::text[], $4::int4[], $5::text[], $6::varchar(2)[], $7::date[], $8::int4[], $9::int8[], $10::bool[], $11::bool[], $12::bool[], $13::text[], $14::bool[]) WITH ORDINALITY AS u(email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, _cov_ord)
),
_cov_mdup_0 AS (
  SELECT s.*, ((row_number() OVER (PARTITION BY s.email ORDER BY s._cov_ord) > 1)) AS _cov_dup
  FROM _cov_msrc_0 AS s
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE NOT (((EXISTS (SELECT 1 FROM desk.guest AS _t0 WHERE _t0.email = s.email)) OR (s._cov_dup) IS TRUE))) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE ((EXISTS (SELECT 1 FROM desk.guest AS _t0 WHERE _t0.email = s.email)) OR (s._cov_dup) IS TRUE)) > 0 -- [ 2] HIT
  ] AS b
  FROM _cov_mdup_0 AS s
  LEFT JOIN desk.guest AS guest ON guest.email = s.email
)
SELECT _cov_p2.b
FROM _cov_p2;

-- ══ query 5 · examples/sql_branch_coverage.py:121 (prove_dml_upsert_and_read_pool) ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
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
  count(*) FILTER (WHERE (email = $1) IS FALSE) > 0 -- [ 2] HIT
]
FROM desk.guest;
```

</details>
<!-- /dorm:probes -->

> [!NOTE]
> **Also in `pgdorm`:** See [Chapter 20 — Testing Your App](../story/20_testing_your_app.md) for the full zero-mock testing pyramid (`compile`, `trace`, `explain`, `to_svg_erd`, and `sql_coverage`), the [Probing Complex & Migration SQL Cookbook](../cookbook/probing_complex_and_migration_sql.md) for live shadow probes on multi-clause CTEs, `MERGE`, and `pgdorm.migrate` internals, and the [Typing & Testing Reference](../reference/typing-and-testing.md#sql_coverage) for every API signature.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 7 · The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) | [Testing Your App →](../story/20_testing_your_app.md) |
<!-- /dorm:nav -->

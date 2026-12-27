# Chapter 20 — Testing Your App

<!-- dorm:hero -->
**SQL Branch Coverage & Testing** · 🕛 Launch Day · 18:00 · ⏱ 16 min read · 🥜🥜◌◌◌

`pool.trace()` · `tr.rtts` · `assert_uses_index()` · `compile()` · `to_svg_erd()`

▶ Run it yourself: [`examples/testing_your_app.py`](../../examples/testing_your_app.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lab -->
> *Launch Day, 18:00. Down in the test lab, Otis the Hippo leans happily beside a single PostgreSQL tank serving four parallel pytest workers.*
>
> **🦛 Otis (happy):** One container, one fresh `t_<hex>` schema per test! Real `COMMIT`s, real `SAVEPOINT`s, real connection pools — and zero tests stepping on each other.
>
> **🦒 Gerald (smug):** Why test against real PostgreSQL? Just mock the database driver — or swap in SQLite for tests!
>
> **👩‍💻 Maya (happy):** SQLite doesn't have `WITHOUT OVERLAPS`, `MERGE … RETURNING`, `SKIP LOCKED`, or `EXPLAIN` index plans. Otis gives us the real Elephant in under a second.

## The mission

Mocking your database hides every bug that matters: missing indexes, N+1 round trips, broken constraints, and drifted SQL shapes. In the final shift, Maya locks down five production invariants in CI against a live PostgreSQL:

1. **Static SQL shape & tags:** assert `= ANY($1)` and trailing `/* op:... */` comments via `pool.compile(...)` with zero DB cost,
2. **Hard RTT budgets:** assert `tr.rtts == 1` across a 3-query pipeline with `pool.trace()`,
3. **Planner index proofs:** assert `plan.assert_no_seq_scan()` and `plan.assert_uses_index("idx_guest_directory")` via `pool.explain(..., pgd.ExplainOptions(disable_seqscan=True))`,
4. **Always-fresh ERDs:** generate deterministic pure-Python SVG diagrams straight from your Python tables with `pgd.to_svg_erd(...)`,
5. **Structural SQL AST branch coverage:** prove every SQL `WHERE`, `CASE`, `JOIN`, `ON CONFLICT`, and `MERGE` branch actually executed in PostgreSQL via `pytest --pgdorm-sql-cov` and `sql_coverage()` (see the [SQL Branch Coverage Guide](../guide/sql-branch-coverage.md)).

> [!WARNING]
> **🦒 Gerald's plan**
>
> Mock `pool.all()` to return fake dicts, or run tests against an in-memory toy database. Every test stays green while someone deletes `idx_guest_directory`, introduces a 40-RTT loop, or breaks a PostgreSQL `CHECK` constraint — and you find out from users at 03:00.

## 1. Per-test schema isolation in one container

![One shared PostgreSQL container isolating parallel pytest workers into fresh t_hex schemas](../assets/art/diagrams/test-isolation.svg)

Instead of mocking PostgreSQL or rolling back giant outer transactions (which breaks `COMMIT` visibility, `LISTEN/NOTIFY`, and multi-connection pools), every test runs in its own isolated database or `t_<hex>` schema inside a shared local PostgreSQL instance.

> [!TIP]
> **Sub-100 ms local test startup (`NativePgCluster` → `warm-docker` → `ephemeral-testcontainers`):** When no explicit `--dsn` / `PGDORM_TEST_DSN` is passed, `pgdorm.testing` auto-discovers local PostgreSQL binaries (such as Homebrew `/opt/homebrew/opt/postgresql@19/bin` on macOS) via `NativePgCluster`, APFS-clones a cached pre-bootstrapped cluster (`cp -c` in ~15 ms) onto an ephemeral port in ~40–80 ms with `FileLock` sharing across `pytest-xdist` workers, and falls back transparently to a reusable `warm-docker` container or `ephemeral-testcontainers` (overridable via `PGDORM_TEST_BACKEND=auto|native|docker`). Per-test database cloning uses `STRATEGY = FILE_COPY` over a reused session `admin_pool`, and `make_db_fixtures(...)` supports opt-in `"template"`, `"reset"`, and `"rollback"` isolation modes for pure CRUD suites.

With `uv add --dev 'pgdorm[testing]'`, the fastest setup is the **3-line `make_db_fixtures(SCHEMA)` shortcut** in `tests/conftest.py` (`from pgdorm.testing import make_db_fixtures` + `globals().update(make_db_fixtures(SCHEMA))`), which wires xdist-safe `pg_dsn`, session-scoped `pg_template`, and isolated per-test `db` fixtures straight from your `SCHEMA = pgd.Registry(...)` manifest:

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#conftest_three_liner title="tests/conftest.py (3-line shortcut)" -->
```python title="tests/conftest.py (3-line shortcut)"
# tests/conftest.py — xdist-safe pg_dsn, pg_template, and per-test db fixtures in 3 lines
namespace.update(make_db_fixtures(SCHEMA))
```
<!-- /dorm:test-code -->

Need full manual control over the container lifecycle or per-test schema hooks? Write the fixtures explicitly:

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#lib_conftest title="tests/conftest.py (manual)" -->
```python title="tests/conftest.py (manual)"
@pytest.fixture(scope="session")
def example_pg_dsn() -> Iterator[str]:
    with postgres_container(image=PG18_IMAGE) as pg_container:
        yield pg_container.get_connection_url()


@pytest.fixture
async def example_db(example_pg_dsn: str) -> AsyncIterator[TestDB]:
    schema = f"t_{uuid4().hex[:12]}"
    async with await pgd.Pool.connect(example_pg_dsn) as admin:
        await admin.create_schema(schema)
    try:
        async with await pgd.Pool.connect(example_pg_dsn, search_path=schema) as pool:
            test_db = TestDB(pool, schema=schema)
            await test_db.create_all(*LIB_REGISTRY.tables)
            yield test_db
    finally:
        async with await pgd.Pool.connect(example_pg_dsn) as admin:
            await admin.drop_schema(schema, cascade=True)
```
<!-- /dorm:test-code -->

## 2. Five invariants every production app should assert

<!-- dorm:code testing_your_app#verify_app_invariants -->
```python title="examples/testing_your_app.py · verify_app_invariants" hl_lines="13 32 52 53 54 60"
async def verify_app_invariants(pool: pgd.Pool, dorm_id: int) -> None:
    # 1. Static SQL shape & pg_stat_statements operation tag check (no DB needed).
    lookup_q = (
        pgd.select(Guest)
        .where(Guest.email.in_any(["jumbo@savanna.org", "bram@tundra.org"]))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .tag("desk.lookup_herd")
    )
    compiled = pool.compile(lookup_q)
    assert "ANY($1)" in compiled.sql
    assert compiled.sql.endswith("/* op:desk.lookup_herd */")
    print(f"SQL tag verified: {compiled.op_tag}")
    # => SQL tag verified: desk.lookup_herd

    # 2. Enforce strict 1-RTT budgets in CI with pool.trace() + structural SQL branch coverage.
    with sql_coverage() as cov:
        async with pool.trace() as tr, pool.pipeline() as pipe:
            h_dorm = pipe.add(pgd.select(Dormitory).where(Dormitory.dormitory_id == dorm_id))
            h_rooms = pipe.add(pgd.select(Room).where(Room.dormitory_id == dorm_id))
            h_guests = pipe.add(lookup_q)
    assert tr.rtts == 1
    assert h_dorm.one().code == "LIS"
    assert len(h_rooms.all()) == 12
    assert len(h_guests.all()) == 2
    cov_report = cov.report()
    assert cov_report.probe_error_queries == ()
    assert_sql_cov(cov_report, fail_under=50.0)
    print(
        f"pipeline budget verified: {tr.statement_count} statements in {tr.rtts} RTT "
        f"(sql branches {cov_report.covered_branches}/{cov_report.total_branches})"
    )
    # => pipeline budget verified: 3 statements in 1 RTT (sql branches 4/6)

    # 3. Verify PostgreSQL chooses your index, never spills to disk, and prints a clean plan tree.
    dir_q = (
        pgd.select(Guest)
        .where(pgd.tuple_(Guest.last_name, Guest.guest_id) > ("Kalahari", 0))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(5)
    )
    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    plan = await pool.explain(
        dir_q, pgd.ExplainOptions(disable_seqscan=True, analyze=True, buffers=True)
    )
    plan.assert_no_seq_scan()
    plan.assert_uses_index(dir_idx)
    plan.assert_no_temp_spill()
    assert plan.execution_time_ms is not None and plan.shared_hit_blocks is not None
    print(plan.format_structure())
    # => Limit
    # =>   -> [Outer] Index Scan using ix__guest__last_name__guest_id__itmxwe on guest
    # =>        index_cond: (ROW(last_name, guest_id) > ROW('Kalahari'::text, '0'::bigint))

    # 4. Generate a deterministic pure-Rust SVG ERD straight from your Python models.
    svg = pgd.to_svg_erd(*ACT1_TABLES)
    assert svg.startswith("<svg") and "guest" in svg
    print(f"ERD generated from {len(ACT1_TABLES)} tables (valid_svg={svg.startswith('<svg')})")
    # => ERD generated from 7 tables (valid_svg=True)
```
<!-- /dorm:code -->

**What just happened**

- `pool.compile(lookup_q)` compiles the query locally — proving constant-shape `= ANY($1)` (one prepared statement regardless of list length) and the exact trailing `/* op:desk.lookup_herd */` tag.
- `async with pool.trace() as tr:` measures the live wire traffic and proves all 3 pipelined statements finished in **1 RTT** (`assert tr.rtts == 1`). If a future refactor accidentally breaks the pipeline into 3 sequential `await`s, CI fails loudly on that exact line.
- `pool.explain(dir_q, pgd.ExplainOptions(disable_seqscan=True, analyze=True, buffers=True))` proves PostgreSQL satisfies the directory query via the composite index with zero sequential scans, zero temporary disk spill (`plan.assert_no_temp_spill()`), and typed runtime timing/buffer metrics (`plan.execution_time_ms`, `plan.shared_hit_blocks`) — while `plan.format_structure()` stays strictly cost- and timing-free for deterministic snapshots.
- `pgd.to_svg_erd(*ACT1_TABLES)` generates a deterministic SVG entity-relationship diagram directly from your models in pure Python — zero Graphviz installation needed, and zero stale hand-drawn diagrams.

> [!TIP]
> **🦛 Otis's basement: curated plan snapshots + explicit assertions**
>
> Never hide performance invariants *only* inside a snapshot file, and avoid blanket-snapshotting `EXPLAIN` plans on every tiny test (where planner choices churn across server majors). Keep explicit `assert tr.rtts == 1`, `plan.assert_uses_index(...)`, `plan.assert_index_only_scan(...)`, and `plan.assert_no_temp_spill()` assertions right in your test bodies, and pin **curated** `ExplainPlan` trees via `make_syrupy_extension()` in a dedicated planner suite (such as [`tests/integration/plans/test_plans.py`](../../tests/integration/plans/test_plans.py)) — see [Planner Guardrails](../guide/house-rules-and-errors.md#planner-guardrails-poolexplain).

## 3. The `pgdorm.testing` toolkit & template databases

Beyond live traces and `EXPLAIN` proofs, `pgdorm.testing` ships first-class helpers for offline SQL assertions, deterministic snapshot normalization, single-source PostgreSQL containers, session-scoped `TemplateDatabase` cloning, per-test `isolated_db(...)`, and 1-RTT `reset_tables(...)`:

<!-- dorm:code testing_your_app#verify_testing_toolkit -->
```python title="examples/testing_your_app.py · verify_testing_toolkit" hl_lines="20 40 58 99 112"
async def verify_testing_toolkit(pool: pgd.Pool) -> None:
    # 5. Offline SQL compilation & assertions with pgdorm.testing (zero DB needed).
    assert pgd.__version__
    probe_q = (
        pgd.select(Dormitory)
        .columns(Dormitory.code)
        .where(Dormitory.country == "PT")
        .order_by(Dormitory.code.asc())
    )
    compiled = compile_query(probe_q)
    assert_compiles(
        probe_q,
        compiled.sql,
        param_types=("VARCHAR(2)",),
        cacheable=True,
    )
    normalized = normalize_sql_for_docs('SELECT code FROM "t_abcdef012345".dormitory')
    assert normalized == "SELECT code FROM dormitory"
    print(f"offline compile verified: {compiled.param_types} ({normalized})")
    # => offline compile verified: ('VARCHAR(2)',) (SELECT code FROM dormitory)

    # 6. Typed Syrupy snapshot extension, 3-line pytest fixtures & PG 18/19 container helpers.
    snapshot_ext = make_syrupy_extension()
    sample_snap: SnapshotValue = normalized
    assert isinstance(sample_snap, str)
    db_fixtures = make_db_fixtures(pgd.Registry(*ACT1_TABLES))
    assert set(db_fixtures) == {"pg_dsn", "pg_template", "db"}
    container = postgres_container(image=PG19_IMAGE)
    assert container.image == PG19_IMAGE and PG18_IMAGE != PG19_IMAGE
    info = PgContainerInfo(
        major_version=19,
        host="127.0.0.1",
        port=5432,
        user=container.username,
        password=container.password,
        database=container.dbname,
    )
    assert info.dsn.startswith("postgresql://")
    print(f"testing helpers ready: {snapshot_ext.__name__} / {container.image}")
    # => testing helpers ready: PgdormSnapshotExtension / postgres:19-alpine

    # 7. Clone a session-scoped TemplateDatabase, run 1-RTT reset_tables, and use isolated_db.
    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)
    test_db = TestDB(pool, schema=SCHEMA)
    assert test_db.schema == SCHEMA
    async with TemplateDatabase(dsn, tables=ACT1_TABLES) as tpl, tpl.clone() as db:
        await seed_lisbon_dorm(db)
        async with db.trace() as tr:
            cleared = await reset_tables(db, *ACT1_TABLES)
        assert tr.rtts == 1
        assert "guest" in cleared
        assert "species_type" not in cleared
        assert await db.all(pgd.select(Guest)) == []
        print(
            f"template clone reset: {len(cleared)} tables cleared in {tr.rtts} RTT "
            f"(template_ready={tpl.name is not None})"
        )
        # => template clone reset: 4 tables cleared in 1 RTT (template_ready=True)

        # 8. Graph-aware test factories & composable matchers against live PostgreSQL.
        unsaved_guest = build(Guest, first_name="Maya", last_name="Savanna")
        assert_matches(unsaved_guest, first_name="Maya", last_name="Savanna", email=contains("@"))
        saved_guest = await create(db, Guest, first_name="Maya", peanut_points=250)
        valid_id: Matcher = not_none() & gt(0)
        assert_matches(
            saved_guest,
            instance_of(
                Guest,
                guest_id=valid_id,
                public_id=instance_of(UUID),
                email=(
                    contains("@example.test")
                    & ~contains(" ")
                    & matching(str.islower, label="lowercase")
                ),
                species_type_id=is_(SpeciesType.SAVANNA),
                loyalty_tier_type_id=any_of(LoyaltyTierType.CALF, LoyaltyTierType.GOLD),
                peanut_points=ge(200) & lt(500),
                phone=anything(),
            ),
        )
        room_factory: Factory[Room] = make_factory(
            Room, defaults={"amenities": ["mud_bath", "reinforced_floor"]}
        )
        rooms = await room_factory.create_many(
            db, [{"number": "R-101", "max_guests": 2}, {"number": "R-102", "max_guests": 4}]
        )
        assert_matches(
            rooms,
            each(
                dormitory_id=rooms[0].dormitory_id,
                max_guests=ge(1) & le(8),
                out_of_service=ne(True),
                amenities=has_length(2) & contains("mud_bath"),
            ),
        )
        assert_matches([r.number for r in rooms], unordered(["R-102", "R-101"]))
        print(f"factories & matchers verified: {len(rooms)} rooms in 1 shared dorm")
        # => factories & matchers verified: 2 rooms in 1 shared dorm

    async with isolated_db(dsn, tables=(Region,)) as iso:
        created_region = await iso.insert(Region(code="EU", name="Europe"))
        assert_matches(created_region, {"code": "EU", "name": "Europe"})
        vet: VetReport = await vet_plans(
            iso,
            [pgd.select(Region).where(Region.code == "EU")],
            policy=pgd.ExplainPolicy(forbid_seq_scan=True),
            options=pgd.ExplainOptions(disable_seqscan=True),
        )
        assert vet.ok and all(isinstance(v, VetViolation) for v in vet.violations)
        print(f"isolated_db rows={len(await iso.all(pgd.select(Region)))}")
        # => isolated_db rows=1
```
<!-- /dorm:code -->

**What just happened**

- `compile_query()` and `assert_compiles()` compile queries locally and verify exact SQL, parameter OID types, and prepared-statement cacheability with zero database connection.
- `normalize_sql_for_docs()` strips ephemeral `t_<hex>` schema prefixes so snapshots and docs stay deterministic across parallel workers, while `make_syrupy_extension()` teaches Syrupy to format typed `Table` rows, `Trace` waves, and `ExplainPlan` trees cleanly.
- `postgres_container(image=PG19_IMAGE)` (or `PG18_IMAGE`) constructs a consistent PostgreSQL test container without duplicating image strings or driver flags across test suites.
- `TemplateDatabase(dsn, tables=..., setup=...)` runs your schema setup once on a dedicated template database and clones fresh isolated `TestDB` databases per test via `async with tpl.clone() as db:` (with automatic schema fallback on `42501` insufficient privilege and teardown connection-leak checks).
- `isolated_db(dsn, tables=..., setup=...)` provisions a standalone per-test database (or fallback schema) in one context manager, and `reset_tables(pool, *tables, exclude=...)` clears mutable rows in reverse FK dependency order inside a single 1-RTT pipeline while leaving `TypeTable` lookup rows untouched.

## What PostgreSQL actually received

<!-- dorm:wire testing_your_app -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 3 statements in 1 round trip (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 3 statements pipelined ──
SELECT dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
FROM core.dormitory
WHERE dormitory_id = $1;
-- → 1 row
SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
FROM ops.room
WHERE dormitory_id = $1;
-- → 12 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = ANY($1)
ORDER BY last_name ASC, guest_id ASC
/* op:desk.lookup_herd */;
-- → 2 rows
```

</details>
<!-- /dorm:wire -->

<!-- dorm:probes testing_your_app -->
<details class="wire" markdown="1">
<summary>🔬 Compiled SQL coverage probes: 4/6 branches (66.7%) across 6 queries (captured live on PostgreSQL)</summary>

```sql
-- ══ query 1 · examples/testing_your_app.py:81 (verify_app_invariants) ══
-- coverage: 1/2 branches (50.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
--   FROM ops.room
--   WHERE dormitory_id = $1
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:true  — dormitory_id = $1
--   [ 2] [MISS 0x] where_predicate:false — dormitory_id = $1  (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (dormitory_id = $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (dormitory_id = $1) IS FALSE) > 0 -- [ 2] MISS
]
FROM ops.room;

-- ══ query 2 · examples/testing_your_app.py:81 (verify_app_invariants) ══
-- coverage: 1/2 branches (50.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
--   FROM core.dormitory
--   WHERE dormitory_id = $1
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:true  — dormitory_id = $1
--   [ 2] [MISS 0x] where_predicate:false — dormitory_id = $1  (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (dormitory_id = $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (dormitory_id = $1) IS FALSE) > 0 -- [ 2] MISS
]
FROM core.dormitory;

-- ══ query 3 · examples/testing_your_app.py:81 (verify_app_invariants) [desk.lookup_herd] ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
--   FROM desk.guest
--   WHERE email = ANY($1)
--   ORDER BY last_name ASC, guest_id ASC
--   /* op:desk.lookup_herd */
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:true  — email = ANY($1)
--   [ 2] [HIT  1x] where_predicate:false — email = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (email = ANY($1)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (email = ANY($1)) IS FALSE) > 0 -- [ 2] HIT
]
FROM desk.guest;

-- ══ query 4 · examples/testing_your_app.py:179 (verify_testing_toolkit) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
--   FROM desk.guest
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 5 · examples/testing_your_app.py:228 (verify_testing_toolkit) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO core.region (code, name, parent_region_id)
--   VALUES ($1, $2, $3)
--   RETURNING region_id, code, name, parent_region_id
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 6 · examples/testing_your_app.py:237 (verify_testing_toolkit) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   SELECT region_id, code, name, parent_region_id
--   FROM core.region
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)
```

</details>
<!-- /dorm:probes -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Verified `= ANY($1)` and `/* op:... */` tags statically with `pool.compile()`
> - [x] Enforced a 1-RTT pipeline budget with `pool.trace()`
> - [x] Proved index usage and ruled out sequential scans with `pool.explain()`
> - [x] Generated a deterministic SVG schema diagram in pure Python with `pgd.to_svg_erd()`
> - [x] Measured structural SQL AST branch coverage directly in PostgreSQL with `pytest --pgdorm-sql-cov` and `sql_coverage()` ([SQL Branch Coverage Guide](../guide/sql-branch-coverage.md))

> [!TIP]
> **🧪 Try it yourself**
>
> Run the entire book's test suite right now against live PostgreSQL:
> `uv run --no-sync pytest tests/docs/test_examples.py -v`
> Every single chapter and runnable example executes, verifies its `# =>` outputs, and compares every wire SQL statement against `examples/__wire__/`.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/plans/test_plans.py`](../../tests/integration/plans/test_plans.py) · [`tests/README.md`](../../tests/README.md) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** Reuse `pgdorm.testing` (`postgres_container`, `TestDB`, `assert_compiles`) in your own pytest `conftest.py` — see the [Library Authors Guide](../guide/library-authors.md) and [Typing & Testing Reference](../reference/typing-and-testing.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"You made it to sunrise. Every room is booked, zero double bookings, 1-RTT pipelines, and CI is green. Go get a pastel de nata — you earned it."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Postgres CodeGraph](../guide/codegraph.md) |  |
<!-- /dorm:nav -->

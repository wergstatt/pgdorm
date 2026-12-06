# Chapter 20 — Moby's Test Lab

<!-- dorm:hero -->
**Path 5 · Chapter 20** · 🕛 Launch Day · 18:00 · ⏱ 8 min read · 🥜🥜◌◌◌

`pool.trace()` · `tr.rtts` · `assert_uses_index()` · `compile()` · `to_svg_erd()`

▶ Run it yourself: [`examples/testing_your_app.py`](../../examples/testing_your_app.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lab -->
> *Launch Day, 18:00. Down in the test lab, Moby the Whale floats happily beside a single PostgreSQL container serving four parallel pytest workers.*
>
> **🐳 Moby (happy):** One container, one fresh `t_<hex>` schema per test! Real `COMMIT`s, real `SAVEPOINT`s, real connection pools — and zero tests stepping on each other.
>
> **🐼 Panda (smug):** Why test against real PostgreSQL? Just mock the database driver — or swap in SQLite for tests!
>
> **👩‍💻 Maya (happy):** SQLite doesn't have `WITHOUT OVERLAPS`, `MERGE … RETURNING`, `SKIP LOCKED`, or `EXPLAIN` index plans. Moby gives us the real Elephant in under a second.

## The mission

Mocking your database hides every bug that matters: missing indexes, N+1 round trips, broken constraints, and drifted SQL shapes. In the final shift, Maya locks down four production invariants in CI against a live PostgreSQL:

1. **Static SQL shape & tags:** assert `= ANY($1)` and trailing `/* op:... */` comments via `pool.compile(...)` with zero DB cost,
2. **Hard RTT budgets:** assert `tr.rtts == 1` across a 3-query pipeline with `pool.trace()`,
3. **Planner index proofs:** assert `plan.assert_no_seq_scan()` and `plan.assert_uses_index("idx_guest_directory")` via `pool.explain(..., disable_seqscan=True)`,
4. **Always-fresh ERDs:** generate deterministic pure-Rust SVG diagrams straight from your Python tables with `pg.to_svg_erd(...)`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Mock `pool.all()` to return fake dicts, or run tests against an in-memory toy database. Every test stays green while someone deletes `idx_guest_directory`, introduces a 40-RTT loop, or breaks a PostgreSQL `CHECK` constraint — and you find out from users at 03:00.

## 1. Per-test schema isolation in one container

![One shared PostgreSQL container isolating parallel pytest workers into fresh t_hex schemas](../assets/art/diagrams/test-isolation.svg)

Instead of mocking PostgreSQL or rolling back giant outer transactions (which breaks `COMMIT` visibility, `LISTEN/NOTIFY`, and multi-connection pools), every test runs in its own isolated `t_<hex>` schema inside a single shared PostgreSQL container.

Drop this into `tests/conftest.py` (with `uv add --dev 'pgdorm[testing]'`):

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#lib_conftest title="tests/conftest.py" -->
```python title="tests/conftest.py"
@pytest.fixture(scope="session")
def example_pg_dsn() -> Iterator[str]:
    with postgres_container(image=PG18_IMAGE) as pg_container:
        yield pg_container.get_connection_url()


@pytest.fixture
async def example_db(example_pg_dsn: str) -> AsyncIterator[TestDB]:
    schema = f"t_{uuid4().hex[:12]}"
    async with await pg.Pool.connect(example_pg_dsn) as admin:
        await admin.create_schema(schema)
    try:
        async with await pg.Pool.connect(example_pg_dsn, search_path=schema) as pool:
            test_db = TestDB(pool, schema=schema)
            await test_db.create_all(*LIB_REGISTRY.tables)
            yield test_db
    finally:
        async with await pg.Pool.connect(example_pg_dsn) as admin:
            await admin.drop_schema(schema, cascade=True)
```
<!-- /dorm:test-code -->

## 2. Four invariants every production app should assert

<!-- dorm:code testing_your_app#verify_app_invariants -->
```python title="examples/testing_your_app.py · verify_app_invariants" hl_lines="13 25 41 47"
async def verify_app_invariants(pool: pg.Pool, dorm_id: int) -> None:
    # 1. Static SQL shape & pg_stat_statements operation tag check (no DB needed).
    lookup_q = (
        pg.select(Guest)
        .where(Guest.email.in_any(["jumbo@savanna.org", "bram@tundra.org"]))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .tag("desk.lookup_herd")
    )
    compiled = pool.compile(lookup_q)
    assert "ANY($1)" in compiled.sql
    assert compiled.sql.endswith("/* op:desk.lookup_herd */")
    print(f"SQL tag verified: {compiled.op_tag}")
    # => SQL tag verified: desk.lookup_herd

    # 2. Enforce strict 1-RTT budgets in CI with pool.trace().
    async with pool.trace() as tr, pool.pipeline() as pipe:
        h_dorm = pipe.add(pg.select(Dormitory).where(Dormitory.dormitory_id == dorm_id))
        h_rooms = pipe.add(pg.select(Room).where(Room.dormitory_id == dorm_id))
        h_guests = pipe.add(lookup_q)
    assert tr.rtts == 1
    assert h_dorm.one().code == "LIS"
    assert len(h_rooms.all()) == 12
    assert len(h_guests.all()) == 2
    print(f"pipeline budget verified: {tr.statement_count} statements in {tr.rtts} RTT")
    # => pipeline budget verified: 3 statements in 1 RTT

    # 3. Verify PostgreSQL chooses your index (disable_seqscan=True catches silent Seq Scans).
    dir_q = (
        pg.select(Guest)
        .where(pg.tuple_(Guest.last_name, Guest.guest_id) > ("Kalahari", 0))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(5)
    )
    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    plan = await pool.explain(dir_q, disable_seqscan=True)
    plan.assert_no_seq_scan()
    plan.assert_uses_index(dir_idx)
    print(f"planner index verified: {dir_idx in plan.summary()}")
    # => planner index verified: True

    # 4. Generate a deterministic pure-Rust SVG ERD straight from your Python models.
    svg = pg.to_svg_erd(*ACT1_TABLES)
    assert svg.startswith("<svg") and "guest" in svg
    print(f"ERD generated from {len(ACT1_TABLES)} tables (valid_svg={svg.startswith('<svg')})")
    # => ERD generated from 7 tables (valid_svg=True)
```
<!-- /dorm:code -->

**What just happened**

- `pool.compile(lookup_q)` compiles the query locally in Rust — proving constant-shape `= ANY($1)` (one prepared statement regardless of list length) and the exact trailing `/* op:desk.lookup_herd */` tag.
- `async with pool.trace() as tr:` measures the live wire traffic and proves all 3 pipelined statements finished in **1 RTT** (`assert tr.rtts == 1`). If a future refactor accidentally breaks the pipeline into 3 sequential `await`s, CI fails loudly on that exact line.
- `pool.explain(dir_q, disable_seqscan=True)` proves PostgreSQL *can* satisfy the directory query via `idx_guest_directory` (with zero sequential scans even on a 3-row test table; as [Chapter 9](09_keyset_pagination_plans.md) notes, production plan choice still depends on live table statistics).
- `pg.to_svg_erd(*ACT1_TABLES)` generates a deterministic SVG entity-relationship diagram directly from your models in Rust — zero Graphviz installation needed, and zero stale hand-drawn diagrams.

> [!TIP]
> **🦀 Ferris' basement: explicit assertions over hidden snapshots**
>
> Snapshotting SQL strings is great for catching unexpected query changes, but never hide your performance invariants *only* inside a snapshot file! Always keep explicit `assert tr.rtts == 1` and `plan.assert_uses_index(...)` assertions right in your test bodies so a reviewer sees immediately what cannot regress.

## 3. The `pgdorm.testing` toolkit & template databases

Beyond live traces and `EXPLAIN` proofs, `pgdorm.testing` ships first-class helpers for offline SQL assertions, deterministic snapshot normalization, single-source PostgreSQL containers, and native wire-protocol template database cloning (`Pool.create_database(..., template=)` / `Pool.drop_database(..., force=True)`):

<!-- dorm:code testing_your_app#verify_testing_toolkit -->
```python title="examples/testing_your_app.py · verify_testing_toolkit" hl_lines="19 26 35"
async def verify_testing_toolkit(pool: pg.Pool) -> None:
    # 5. Offline SQL compilation & assertions with pgdorm.testing (zero DB needed).
    probe_q = (
        pg.select(Dormitory)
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

    # 6. Typed Syrupy snapshot extension & single-source PostgreSQL 18 container helper.
    snapshot_ext = make_syrupy_extension()
    container = postgres_container(image=PG18_IMAGE)
    assert container.image == PG18_IMAGE
    print(f"testing helpers ready: {snapshot_ext.__name__} / {container.image}")
    # => testing helpers ready: PgdormSnapshotExtension / postgres:18-alpine

    # 7. Wrap a Pool in TestDB and clone/drop an isolated template database over native wire DDL.
    test_db = TestDB(pool, schema=SCHEMA)
    assert test_db.schema == SCHEMA
    await test_db.drop_database(SCRATCH_DB, if_exists=True, force=True)
    await test_db.create_database(SCRATCH_DB, template="template0")
    try:
        print(f"template DB cloned: {SCRATCH_DB} (schema={test_db.schema})")
        # => template DB cloned: ex_testing_lab_clone (schema=ex_testing_your_app)
    finally:
        await test_db.drop_database(SCRATCH_DB, if_exists=True, force=True)
```
<!-- /dorm:code -->

**What just happened**

- `compile_query()` and `assert_compiles()` compile queries locally in Rust and verify exact SQL, parameter OID types, and prepared-statement cacheability with zero database connection.
- `normalize_sql_for_docs()` strips ephemeral `t_<hex>` schema prefixes so snapshots and docs stay deterministic across parallel workers, while `make_syrupy_extension()` teaches Syrupy to format typed `Table` rows, `Trace` waves, and `ExplainPlan` trees cleanly.
- `postgres_container(image=PG18_IMAGE)` constructs a consistent PostgreSQL test container without duplicating image strings or driver flags across test suites.
- `TestDB` wraps a `Pool` pinned to an isolated schema, and `create_database(..., template="template0")` / `drop_database(..., force=True)` clone and tear down full scratch databases over the native wire protocol — zero `psql` subprocesses required.

## What PostgreSQL actually received

<!-- dorm:wire testing_your_app -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 38 statements in 9 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 27 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS desk;
CREATE OR REPLACE FUNCTION desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
COMMENT ON FUNCTION desk.immutable_unaccent(TEXT) IS 'unaccent dictionary is pinned to public.unaccent';
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_vjlybvfa PRIMARY KEY (species_type_id),
  CONSTRAINT uq_gctslywg UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_isqnmxfy PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq_wzwrddnw UNIQUE (code)
);
INSERT INTO core.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
);
INSERT INTO core.loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS core.dormitory (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country VARCHAR(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME NOT NULL,
  check_out TIME NOT NULL,
  city_tax NUMERIC(10, 2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL,

  CONSTRAINT pk_urpuwojh PRIMARY KEY (dormitory_id),
  CONSTRAINT uq_ivjxbpoj UNIQUE (code),
  CONSTRAINT fk_hemmicsd FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_injmsxfq
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS ops.room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number VARCHAR(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_firfkjph PRIMARY KEY (room_id),
  CONSTRAINT uq_shlxfdur UNIQUE (dormitory_id, number),
  CONSTRAINT fk_jwckuaya FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_bychcyoy FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500),
  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8)
);
CREATE INDEX IF NOT EXISTS ix_cgjpzwul
  ON ops.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON ops.room (room_category_type_id);
CREATE TABLE IF NOT EXISTS desk.guest (
  guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  public_id UUID NOT NULL DEFAULT uuidv7(),
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL,
  species_type_id INTEGER NOT NULL DEFAULT 1,
  phone TEXT,
  country VARCHAR(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_wseermiz PRIMARY KEY (guest_id),
  CONSTRAINT uq_nrhxillz UNIQUE (public_id),
  CONSTRAINT uq_euqhjqyj UNIQUE (email),
  CONSTRAINT fk_tfsdyncw FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_gxlavurt FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix_rgcvnxex
  ON desk.guest USING gin ((desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON desk.guest (loyalty_tier_type_id);
COMMIT;

-- ── round trip 2 · 2 statements pipelined ──
BEGIN;
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 3 ──
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8), ($9, $10, $11, $12, $13, $14, $15, $16), ($17, $18, $19, $20, $21, $22, $23, $24), ($25, $26, $27, $28, $29, $30, $31, $32), ($33, $34, $35, $36, $37, $38, $39, $40), ($41, $42, $43, $44, $45, $46, $47, $48), ($49, $50, $51, $52, $53, $54, $55, $56), ($57, $58, $59, $60, $61, $62, $63, $64), ($65, $66, $67, $68, $69, $70, $71, $72), ($73, $74, $75, $76, $77, $78, $79, $80), ($81, $82, $83, $84, $85, $86, $87, $88), ($89, $90, $91, $92, $93, $94, $95, $96)
RETURNING room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service;
-- → 12 rows

-- ── round trip 4 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at;
-- → 3 rows

-- ── round trip 5 ──
COMMIT;

-- ── round trip 6 · 3 statements pipelined ──
SELECT dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
FROM core.dormitory
WHERE dormitory_id = $1;
-- → 1 row
SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
FROM ops.room
WHERE dormitory_id = $1;
-- → 12 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
WHERE email = ANY($1)
ORDER BY last_name ASC, guest_id ASC
/* op:desk.lookup_herd */;
-- → 2 rows

-- ── round trip 7 ──
DROP DATABASE IF EXISTS ex_testing_lab_clone WITH (FORCE);

-- ── round trip 8 ──
CREATE DATABASE ex_testing_lab_clone TEMPLATE template0;

-- ── round trip 9 ──
DROP DATABASE IF EXISTS ex_testing_lab_clone WITH (FORCE);
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Verified `= ANY($1)` and `/* op:... */` tags statically with `pool.compile()`
> - [x] Enforced a 1-RTT pipeline budget with `pool.trace()`
> - [x] Proved index usage and ruled out sequential scans with `pool.explain()`
> - [x] Generated a deterministic SVG schema diagram in pure Rust with `pg.to_svg_erd()`

> [!TIP]
> **🧪 Try it yourself**
>
> Run the entire book's test suite right now against live PostgreSQL:
> `uv run --no-sync pytest tests/docs/test_examples.py -v`
> Every single chapter from 1 to 20 executes, verifies its `# =>` outputs, and compares every wire SQL statement against `examples/__wire__/`.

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
| [← Chapter 18 · The Booking Desk API](18_web_api_and_telemetry.md) | [Epilogue →](epilogue.md) |
<!-- /dorm:nav -->

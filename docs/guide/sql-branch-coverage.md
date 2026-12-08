# Structural SQL AST Branch Coverage

<!-- dorm:comic scene=lab -->
> *Launch week in Moby's Test Lab. Maya stares at a bright green 100% Python branch coverage badge.*
>
> **🐼 Panda (smug):** 100% Python branch coverage! Ship it!
>
> **👩‍💻 Maya (worried):** Every Python `if` ran — but our `WHERE`, `CASE WHEN`, `LEFT JOIN`, and `ON CONFLICT` arms all execute *inside PostgreSQL*. `coverage.py` is completely blind to them!
>
> **🦀 Ferris (happy):** Because `pgdorm` compiles every query from a typed Rust AST with zero raw SQL, I know every single SQL branch statically — and I can prove which ones PostgreSQL actually hit.
>
> **🐳 Moby (happy):** Run `pytest --pgdorm-sql-cov` once, merge across `-n 4` workers, and watch dead SQL branches light up on the exact file and line!

---

## The blind spot in 100% Python coverage

Standard coverage tools (`coverage.py`, `pytest-cov`) stop at the database driver boundary. A single Python line:

- `pg.select(Guest).where((Guest.country == "PT") | (Guest.peanut_points >= 50))`
- `pg.case((Guest.peanut_points >= 50, pg.lit("vip")), else_=pg.lit("standard"))`
- `pg.insert_many(Guest, rows).on_conflict_do_update(Guest.email, by_name=True)`

counts as **100% covered in Python** the moment it executes once — even if the `else_` arm never matched, the `LEFT JOIN` never saw an unmatched row, the `UPDATE` never hit 0 rows, or the `ON CONFLICT` path never actually conflicted in PostgreSQL.

`pgdorm` closes that blind spot with **Structural SQL AST Branch Coverage**: deterministic, AST-derived branch measurement executed directly inside PostgreSQL with **zero raw SQL**, **zero mocks**, and **zero overhead in production**.

---

## Core promise: "Tested iff proven in PostgreSQL"

Every soundness rule in `pgdorm`'s coverage engine is designed to prevent **both** false positives (claiming a branch ran when it did not) and noisy impossible branches:

1. **Zero-overhead production path (default OFF)**: When coverage is inactive, Python checks a single module-level integer gate (`~5 ns`, zero allocations, zero stack inspection, zero probe compilation) and Rust executes the unmodified hot path.
2. **Value-invariant static branch catalog**: A query's branch list (`SqlBranchKind`: `WHERE`, `HAVING`, `QUALIFY`, `FILTER (WHERE ...)`, `CASE WHEN`, `COALESCE`, `NULLIF`, outer `JOIN`, set ops, recursive CTEs, `UPDATE`/`DELETE` match, `ON CONFLICT`, `MERGE`) is derived purely from `(QueryAst, SchemaNullability)` keyed by `ShapeHash`. Identical queries always produce identical branch IDs across every `pytest-xdist` worker.
3. **`NOT NULL` 3-valued logic pruning**: Columns proven `NOT NULL` in your `pg.Table` schema (and not on the nullable side of an outer join or `ROLLUP`/`CUBE` subtotal) never emit dead `unknown` (`NULL`) branches.
4. **2-valued short-circuit barriers**: Guarded probes evaluate nested `CASE WHEN` expressions that return non-null `bool` (`false` when short-circuited), preventing division-by-zero traps (such as `denom <> 0 AND total / denom > 5`) and eliminating false `unknown` hits.
5. **Trace, cache, and `pg_stat_statements` invisibility**: Probes run unnamed inside a self-healing `SAVEPOINT _pgdorm_cov` (0 subxids on read-only statements), carry no `/* op:... */` tag, and are completely excluded from `pool.trace()`, `TelemetrySink`, `PoolCounters`, and prepared-statement caches. Existing `assert tr.rtts == 1` and `pg_stat_statements` O(1) `queryid` tests stay 100% green under `--pgdorm-sql-cov`.
6. **`ReadPool` and PgBouncer safe**: Pure read queries wrap standalone probes in `BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY ... COMMIT` (snapshot-exact on `ReadPool`); write/locking batches use `READ COMMITTED`; all probes work identically under `PoolMode.TRANSACTION` (PgBouncer / RDS Proxy / Supavisor).

---

## 1. Quickstart with `pytest --pgdorm-sql-cov`

`pgdorm` registers a zero-dependency `pytest11` plugin (`pgdorm.testing._pytest_plugin`) automatically — no extra packages required and `import pgdorm.testing` never imports `pytest`:

```bash
# Measure SQL AST branch coverage across your test suite (term-missing by default)
pytest --pgdorm-sql-cov

# Attribute coverage to specific packages or paths (repeatable, mirrors --cov=<pkg>)
pytest --pgdorm-sql-cov --pgdorm-sql-cov-source=myapp --pgdorm-sql-cov-source=billing

# Parallel pytest-xdist workers merge automatically on the controller + CI floor gate
pytest -n 4 --pgdorm-sql-cov --pgdorm-sql-cov-fail-under=90 \
  --pgdorm-sql-cov-report=term-missing \
  --pgdorm-sql-cov-report=json:artifacts/sql-cov.json
```

| Flag | Behavior |
| :--- | :--- |
| `--pgdorm-sql-cov` | Enable session-wide SQL AST branch coverage. |
| `--pgdorm-sql-cov-source=<pkg_or_path>` | Repeatable attribution filter (mirrors `pytest-cov`'s `--cov`). Auto-enables collection. |
| `--pgdorm-sql-cov-fail-under=<pct>` | Float in `0..100`; fails CI if combined coverage is below `<pct>`, **or** if `<pct> > 0` and 0 coverable SQL branches ran (guards against vacuous passes). Auto-enables collection. |
| `--pgdorm-sql-cov-report=<spec>` | Repeatable: `term`, `term-missing` (default when active), or `json:<path>` (auto-creates parent directories). |

Under `pytest-xdist` (`-n 4`), each worker serializes a compact primitive payload into `config.workeroutput`, and the controller merges all workers by `ShapeHash` (bitwise OR of hit masks, summed hit counts, unioned callsites) before printing `term-missing`, writing JSON, and enforcing `--pgdorm-sql-cov-fail-under`.

---

## 2. Programmatic `sql_coverage()` and the `sql_cov` fixture

Use `sql_coverage(...)` directly in scripts or tests — or inject the function-scoped `sql_cov` pytest fixture — to inspect `SqlCoverageReport`, `SqlQueryCoverage`, `SqlBranch`, `SqlBranchKind`, and `SqlCallsite` programmatically:

<!-- dorm:code sql_branch_coverage#prove_where_and_case_branches -->
```python title="examples/sql_branch_coverage.py · prove_where_and_case_branches" hl_lines="47"
async def prove_where_and_case_branches(pool: pg.Pool) -> SqlCoverageReport:
    # Measure WHERE, CASE, COALESCE, NULLIF, and LEFT JOIN branches without altering pool.trace().
    tier = pg.case(
        (Guest.peanut_points >= 50, pg.lit("vip")),
        else_=pg.lit("standard"),
    )
    guest_summary = (
        pg.select(Guest)
        .columns(
            Guest.guest_id,
            tier,
            pg.coalesce(Guest.phone, pg.lit("no-phone")),
            pg.nullif(Guest.country, pg.lit("PT")),
        )
        .where((Guest.country == "PT") | (Guest.peanut_points >= 0))
        .order_by(Guest.guest_id.asc())
        .tag("desk.guest_branch_summary")
    )
    room_coverage_q = (
        pg.select(Dormitory)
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

**What just happened**

- `with sql_coverage() as cov:` activates structural probing for the block while `async with pool.trace() as tr:` still observes `tr.rtts == 1` and `tr.statement_count == 1`.
- Every query records its static `branches`, `callsites` (`file`, `line`, `function`), `hit_mask`, and `hit_counts` keyed by `shape_hash`.

---

## 3. DML, `ON CONFLICT`, pipelines, and `ReadPool`

Write statements (`UPDATE`, `DELETE`, `INSERT ... ON CONFLICT`, `MERGE`) execute pre-mutation shadow probes on the exact pre-image snapshot inside the same 1-RTT pipeline, while `DmlMatch` (`non_zero_rows` vs `zero_rows`) and targetless `ON CONFLICT DO NOTHING` outcomes are derived directly from PostgreSQL's `CommandComplete` row count:

<!-- dorm:code sql_branch_coverage#prove_dml_upsert_and_read_pool -->
```python title="examples/sql_branch_coverage.py · prove_dml_upsert_and_read_pool" hl_lines="52"
async def prove_dml_upsert_and_read_pool(pool: pg.Pool) -> SqlCoverageReport:
    # Probe UPDATE (0-row + matched), ON CONFLICT (inserted + conflicted), and ReadPool in 1 RTT.
    ro = pool.read_only()
    with sql_coverage() as cov:
        async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            h_hit = pipe.add(
                pg.update(Guest)
                .set(peanut_points=Guest.peanut_points + 10)
                .where(Guest.email == "jumbo@savanna.org")
                .returning(Guest.guest_id)
            )
            h_miss = pipe.add(
                pg.update(Guest)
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
            pg.insert_many(Guest, upsert_batch)
            .on_conflict_do_update(Guest.email, by_name=True)
            .returning(Guest.email)
        )
        await ro.one(pg.select(Guest).where(Guest.email == "nala@okavango.org"))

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

## 4. Merging reports across suites and enforcing floors

Combine JSON reports across separate test tiers (for example docs examples, direct PostgreSQL integration tests, and PgBouncer transaction-pooling tests) with `report.merge(...)` or `SqlCoverageReport.merge_json_files(...)`:

<!-- dorm:code sql_branch_coverage#merge_and_enforce_reports -->
```python title="examples/sql_branch_coverage.py · merge_and_enforce_reports" hl_lines="14"
async def merge_and_enforce_reports(
    read_report: SqlCoverageReport,
    write_report: SqlCoverageReport,
) -> None:
    # Merge reports across suites, round-trip JSON, and enforce a minimum SQL branch floor.
    combined = read_report.merge(write_report)
    roundtripped = SqlCoverageReport.from_json(combined.to_json())
    assert roundtripped.covered_branches == combined.covered_branches
    assert roundtripped.total_branches == combined.total_branches
    summary = combined.format_term(show_missing=True)
    assert "TOTAL" in summary or combined.total_branches > 0
    combined.assert_min_coverage(50.0)
    print(f"combined queries={len(combined.queries)}, total_branches={combined.total_branches}")
    # => combined queries=5, total_branches=23
```
<!-- /dorm:code -->

---

## 5. Honest accounting for unprobeable queries

Some PostgreSQL statements cannot be safely shadow-probed without double-executing side effects or diverging from the main statement:

- **Writable CTEs** (`WITH ... INSERT/UPDATE/DELETE/MERGE`) -> `unprobeable_reason = "writable_cte"`
- **Volatile or side-effecting functions** (`random()`, `nextval()`, `currval()`, `pg_notify()`, `set_config()`, undeclared user PL/pgSQL) -> `unprobeable_reason = "volatile_function:<name>"`
- **`FOR UPDATE SKIP LOCKED`** -> `unprobeable_reason = "skip_locked"`

`pgdorm` **never** double-executes these statements and **never** silently marks them 100% covered. Instead, they are excluded from the coverable denominator and listed explicitly under `report.unprobeable_queries` in both `term-missing` and JSON output. Declared `IMMUTABLE` / `STABLE` `@pg.function` routines and PostgreSQL's read-only `pg_catalog` introspection functions (`format_type`, `pg_get_expr`, `pg_get_indexdef`, etc.) are safely probed.

---

## 6. Supercharging CI and agentic coding loops

Because `--pgdorm-sql-cov-report=json:<path>` emits every missed SQL branch with its exact Python callsite (`file`, `line`, `function`), `sql_fragment`, `kind`, and `outcome`, coding agents and CI gates can close the loop automatically:

```mermaid
flowchart LR
    A["Run pytest --pgdorm-sql-cov --pgdorm-sql-cov-report=json:sql-cov.json"] --> B["Inspect missed branches + Python callsite"]
    B --> C{"All SQL arms tested?"}
    C -- "No" --> D["Add test case targeting missed WHERE / CASE / JOIN / ON CONFLICT arm"]
    D --> A
    C -- "Yes" --> E["Green CI floor (--pgdorm-sql-cov-fail-under)"]
```

---

## Live wire transcript

Notice that the live wire transcript below shows **only** the application SQL statements — coverage probes stay completely invisible to `pool.trace()` and wire recorders:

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
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord
ON CONFLICT (email) DO UPDATE SET
  first_name = EXCLUDED.first_name,
  last_name = EXCLUDED.last_name,
  species_type_id = EXCLUDED.species_type_id,
  phone = EXCLUDED.phone,
  country = EXCLUDED.country,
  birth_date = EXCLUDED.birth_date,
  loyalty_tier_type_id = EXCLUDED.loyalty_tier_type_id,
  peanut_points = EXCLUDED.peanut_points,
  preferences = EXCLUDED.preferences,
  marketing_opt_in = EXCLUDED.marketing_opt_in
RETURNING email;
-- → 2 rows

-- ── round trip 5 · 3 statements pipelined ──
BEGIN READ ONLY;
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1;
-- → 1 row
COMMIT;
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **Also in `pgdorm`:** See [Chapter 20 — Moby's Test Lab](../story/20_testing_your_app.md) for the full zero-mock testing pyramid (`compile`, `trace`, `explain`, `to_svg_erd`, and `sql_coverage`) and the [Typing & Testing Reference](../reference/typing-and-testing.md#sql_coverage) for every API signature.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Why pgdorm?](why-pgdorm.md) | [Coming From Another ORM? →](coming-from-other-orms.md) |
<!-- /dorm:nav -->

# Structural SQL AST Branch Coverage

100% Python branch coverage still leaves every `WHERE`, `CASE WHEN`, `LEFT JOIN`, and `ON CONFLICT` branch inside PostgreSQL unmeasured. Because `pgdorm` compiles every query from a typed Rust AST with zero raw SQL, `pytest --pgdorm-sql-cov` enumerates every SQL branch statically, proves which ones PostgreSQL actually executed, and merges across `-n 4` workers down to the exact file and line.

*Prefer a narrative walkthrough? See [Chapter 20 — Testing Your App](../story/20_testing_your_app.md) in **The Elephant Dormitory**.*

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
2. **Value-invariant static branch catalog**: A query's branch list (24 `SqlBranchKind` variants across `WHERE`, `HAVING`, `FILTER (WHERE ...)`, `CASE WHEN`, `COALESCE`, `NULLIF`, outer `JOIN`, set ops, recursive CTEs, `UPDATE`/`DELETE` match, `ON CONFLICT`, `MERGE`, `include`, seek cursors, optimistic locks, `GREATEST`/`LEAST`, `LIMIT`/`OFFSET`, `DISTINCT`, and array predicates) is derived purely from `(QueryAst, SchemaNullability)` keyed by `ShapeHash`. Identical queries always produce identical branch IDs across every `pytest-xdist` worker.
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
| `--pgdorm-sql-cov-source=<pkg_or_path>` | Repeatable attribution filter (mirrors `pytest-cov`'s `--cov`). Auto-enables collection and unexecuted `PreparedQuery` tracking. |
| `--pgdorm-sql-cov-omit=<glob>` | Repeatable `fnmatch` exclusion pattern (for example `tests/*` or `*/migrations/*`) skipping matching callsites. Auto-enables collection. |
| `--pgdorm-sql-cov-fail-under=<pct>` | Float in `0..100`; fails CI if combined coverage is below `<pct>`, **or** if `<pct> > 0` and 0 coverable SQL branches ran (guards against vacuous passes), **or** if any `pytest-xdist` worker crashed before reporting. Auto-enables collection. |
| `--pgdorm-sql-cov-fail-on-probe-error` | Fails the test run if any SQL coverage probe raised an error instead of silently ignoring broken probes. Auto-enables collection. |
| `--pgdorm-sql-cov-fail-on-unprobeable` | Fails the test run if any executed query is unprobeable without an explicit `.allow_unprobeable(reason=...)` acknowledgement. Mirrors `--fail-on-unprobeable` in `tools/sql_cov_combine.py`. Auto-enables collection. |
| `--pgdorm-sql-cov-fail-on-stale-ack` | Fails the test run if any `.allow_unprobeable(reason=...)` marker annotates a query that is now probeable (preventing stale waivers after engine upgrades). Auto-enables collection. |
| `--pgdorm-sql-cov-baseline=<path>` | Path to a baseline JSON coverage report to diff against for regression checks. Auto-enables collection. |
| `--pgdorm-sql-cov-fail-on-regression` | Fails the test run if coverage regresses vs `--pgdorm-sql-cov-baseline` (regressed branches, new unprobeable queries, new probe errors, or dropped total %). Requires `--pgdorm-sql-cov-baseline`. |
| `--pgdorm-sql-cov-strict` | Opt-in strict SQL branch extraction profile (adds `GREATEST`/`LEAST` winner arms and strict schema-constraint branch extraction). Auto-enables collection. |
| `--pgdorm-sql-cov-exact-counts` | Disable the 100%-saturation probe fast path so shadow probes continue running for exact per-branch `hit_counts`. Auto-enables collection. |
| `--pgdorm-sql-cov-base-dir=<dir>` | Base directory used to normalize repo-relative POSIX paths in exported terminal, LCOV, Cobertura, and Code Quality reports. |
| `--pgdorm-sql-cov-report=<spec>` | Repeatable: `term`, `term-missing` (default when active), `json:<path>`, `lcov:<path>`, `cobertura:<path>`, or `codequality:<path>` (auto-creates parent directories). |

For per-test overrides of the `sql_cov` fixture (such as turning on `strict=True`, `exact_counts=True`, `omit=...`, or `include_unexecuted_prepared=True` in one test), attach `@pytest.mark.sql_cov(...)`.

Under `pytest-xdist` (`-n 4`), each worker serializes a compact primitive payload into `config.workeroutput`, and the controller merges all workers by `ShapeHash` (bitwise OR of hit masks, summed hit counts, unioned callsites) before printing `term-missing`, writing JSON, and enforcing `--pgdorm-sql-cov-fail-under`.

### What the terminal report looks like

Running `pytest --pgdorm-sql-cov --pgdorm-sql-cov-fail-under=90` prints a per-query summary with exact Python callsites, every missed SQL branch, any unprobeable statements, and the floor check:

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

### Persisting defaults in `pyproject.toml`

Add the flags to `[tool.pytest.ini_options]` so every local run and CI job enforces the same source filter, JSON artifact, and branch floor automatically:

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
```python title="examples/sql_branch_coverage.py · merge_and_enforce_reports" hl_lines="17 18 19 20 21 22 23 24 25 26"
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
    assert "TOTAL:" in summary
    combined.assert_min_coverage(50.0)
    lines = summary.splitlines()
    misses = [ln.strip().split(" (", 1)[0] for ln in lines if "MISS " in ln]
    for line in (lines[0], *misses, lines[-1].rsplit(" (", 1)[0]):
        print(line)
    # => pgdorm SQL Branch Coverage
    # => MISS where_clause:filtered_out — country = $1 OR peanut_points >= $2
    # => MISS where_predicate:true — country = $1
    # => MISS where_predicate:unknown — country = $1
    # => MISS where_predicate:false — peanut_points >= $1
    # => MISS case_arm:when[0] — peanut_points >= $1
    # => MISS coalesce_arg:arg[0] — phone
    # => MISS nullif_outcome:equal — nullif(country, $1)
    # => MISS join_match:unmatched — LEFT JOIN room
    # => TOTAL: 15/23 branches (65.2%) across 5 queries
```
<!-- /dorm:code -->

---

## 5. 3-Tier Verifiability Matrix, `inspect_coverage()`, and the 562-Builtin Catalog

Every PostgreSQL operation in `pgdorm` falls into one of three explicit, non-overlapping verifiability tiers — no silent skips and no false 100% claims:

| Tier | Category | Examples | Coverage Behavior & CI Gate |
| :--- | :--- | :--- | :--- |
| **Tier 1** | **Coverage-Verifiable Arm** | Standard `SELECT` / `INSERT` / `UPDATE` / `DELETE` / `MERGE`, `WHERE` / `CASE` / `COALESCE` / `NULLIF` / outer `JOIN` / set ops / recursive CTEs, and any of the **562 `pg_proc`-verified built-in functions** | Every AST branch is statically enumerated and proven live in PostgreSQL via unnamed `SAVEPOINT _pgdorm_cov` shadow probes. Enforced by `--pgdorm-sql-cov-fail-under` and `--pgdorm-sql-cov-fail-on-probe-error`. |
| **Tier 2** | **AST-Skipped / `.allow_unprobeable(reason=...)` Arm** | Writable CTEs (`writable_cte`), volatile or deceptive-stable built-ins (`volatile_function:<name>` such as `uuidv7()`, `random()`, `nextval()`, `set_config()`, `pg_notify()`), and `FOR UPDATE SKIP LOCKED` (`skip_locked`) | Never double-executed and never counted as covered; reported under `report.unprobeable_queries`. Under `--pgdorm-sql-cov-fail-on-unprobeable` (or `tools/sql_cov_combine.py --fail-on-unprobeable`), every unprobeable query must either be refactored into Tier 1 or explicitly acknowledged with `.allow_unprobeable(reason="...")`. |
| **Tier 3** | **Out-of-Band DDL & Locks** | `CREATE TABLE`, `ALTER TABLE`, `CREATE INDEX CONCURRENTLY`, `LOCK TABLE`, `LISTEN/NOTIFY`, `CREATE/DROP DATABASE` | Not query-AST statements; verified directly by PostgreSQL execution, planner/schema tests, `pgdorm drift`, and ledger snapshot hashes rather than branch probes. |

### Zero-Docker static inspection with `inspect_coverage(stmt)`

Call `inspect_coverage(stmt)` (exported from `pgdorm.testing`) in pure unit tests to inspect a query's static `SqlBranch` catalog, compiled `probe_sql`, `is_probeable`, `unprobeable_reason`, and `.allow_unprobeable(reason=...)` acknowledgement without connecting to PostgreSQL:

<!-- dorm:code sql_branch_coverage#inspect_static_coverage -->
```python title="examples/sql_branch_coverage.py · inspect_static_coverage" hl_lines="18"
def inspect_static_coverage() -> None:
    # Statically inspect verifiable and acknowledged unprobeable queries without PostgreSQL.
    verifiable = inspect_coverage(pg.select(Guest).where(Guest.peanut_points >= 50))
    assert verifiable.is_probeable is True
    assert verifiable.probe_sql is not None
    unprobeable = inspect_coverage(
        pg.select_expr(pg.func("uuidv7")).allow_unprobeable(reason="volatile uuidv7 generation")
    )
    assert unprobeable.is_probeable is False
    assert unprobeable.unprobeable_ack_reason == "volatile uuidv7 generation"
    discovered = discover_queries(sys.modules[__name__])
    assert GUEST_BY_EMAIL in discovered
    print(
        f"inspect branches={len(verifiable.branches)} "
        f"reason={unprobeable.unprobeable_reason} "
        f"ack={unprobeable.unprobeable_ack_reason!r}"
    )
    # => inspect branches=2 reason=volatile_function:uuidv7 ack='volatile uuidv7 generation'
```
<!-- /dorm:code -->

### 562 `pg_proc`-verified PostgreSQL built-in catalog & lazy extension volatility cache

`pgdorm-compiler` maintains a single Rust catalog of **562 `pg_proc`-verified PostgreSQL built-in functions** verified continuously against live `pg_catalog.pg_proc` metadata (`provolatile`, `prokind`, `proretset`, and 3-valued nullability rules). Every entry is guaranteed to have zero `VOLATILE` overloads, while volatile functions (`uuidv7`, `gen_random_uuid`, `random`, `nextval`, `set_config`, `pg_notify`, advisory locks) and deceptive-`STABLE` state mutators are deliberately excluded so shadow probes can never mutate database or session state. PostgreSQL's read-only `pg_catalog` introspection functions (`format_type`, `pg_get_expr`, `pg_get_indexdef`, etc.) are automatically probe-safe as well.

When a query calls an extension or user-defined SQL function outside the built-in 562-entry catalog (for example `pg_trgm`, `postgis`, or a custom `IMMUTABLE` helper), the runtime checks `pg_catalog.pg_proc` **silently and lazily once per pool** — caching functions whose overloads are strictly non-volatile (`provolatile IN ('i', 's')` with zero `VOLATILE` overloads) so extension queries probe automatically with zero manual allow-lists while keeping volatile user functions safely excluded.

### Semantic provenance, schema-side coverage, strict mode, dead queries & saturation fast path

- **Semantic sugar provenance & table-filter rollups**: Shortcut DML and read helpers (`pool.get`, `pool.exists`, `pool.update`, `insert_many`) carry transparent AST provenance rather than polluting reports with synthetic boilerplate branches, and reusable `Table.__filters__` predicates roll up once per table (`table_filter:<table>`) across all queries that inherit them.
- **Schema-side `Check`, `Exclude`, `Generated`, and `Policy` coverage + `assert_rls_coverage()`**: `pg.Check`, `pg.Exclude`, `pg.Generated`, and `pg.Policy` retain their typed Rust AST expressions so DML executions roll up constraint pass/violation and generated-expression branches directly onto the table definition. For Row-Level Security `USING` policies, call `await assert_rls_coverage(admin_pool, Table, role=..., local_settings=...)` to prove both `allowed` and `filtered_out` branches in a single read-only 1-RTT pipeline (paused from app coverage) without weakening production role boundaries.
- **Opt-in strict branch profile (`--pgdorm-sql-cov-strict` / `strict=True`)**: Enables stricter AST branch extraction, including `GREATEST(...)` and `LEAST(...)` argument-winner branches and strict schema-side checks.
- **Dead-query tracking (`PreparedQuery` + `discover_queries()`)**: Passing `--pgdorm-sql-cov-source` (or `sql_coverage(SqlCoverageConfig(include_unexecuted_prepared=True))`) surfaces every registered `pg.prepare(...)` query that never executed during the test run at 0% coverage. Combine with `pgdorm.testing.discover_queries("myapp.queries")` to import a package recursively and statically inspect every module-level `PreparedQuery`, `Executable`, and zero-argument query builder in CI.
- **100%-saturation probe fast path (`--pgdorm-sql-cov-exact-counts`)**: Once every branch of a `ShapeHash` has been proven hit in the current session, `pgdorm` skips redundant shadow probes on subsequent executions of that query automatically — cutting test-suite overhead sharply on hot loops while preserving 100% branch soundness. Pass `--pgdorm-sql-cov-exact-counts` (or `sql_coverage(SqlCoverageConfig(exact_counts=True))`) whenever you need exact per-branch hit counts beyond saturation.
- **Fail-closed probe assertions**: `assert_sql_cov(report, fail_under=100.0)` fails on both unacknowledged unprobeable queries and probe errors (`allow_probe_errors=False` by default), and `--pgdorm-sql-cov-fail-on-stale-ack` catches obsolete `.allow_unprobeable(...)` waivers once a query becomes probeable.

---

## 6. CI pipeline integration & agentic coding loops

Because `--pgdorm-sql-cov-report=json:<path>` emits every missed SQL branch with its exact Python callsite (`file`, `line`, `function`), `sql_fragment`, `kind`, and `outcome`, CI gates and coding agents can close the loop automatically:

<div class="dorm-flow" role="figure" aria-label="CI and agentic SQL branch coverage feedback loop">
  <div class="dorm-flow__steps">
    <div class="dorm-flow__node">
      <span class="dorm-flow__kicker">1 · Run</span>
      <span class="dorm-flow__title"><code>pytest --pgdorm-sql-cov</code></span>
      <span class="dorm-flow__desc">Emit <code>--pgdorm-sql-cov-report=json:sql-cov.json</code></span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node dorm-flow__node--amber">
      <span class="dorm-flow__kicker">2 · Inspect</span>
      <span class="dorm-flow__title">Missed SQL branches + Python callsite</span>
      <span class="dorm-flow__desc">Pinpoint exact file, line, fragment, and outcome</span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node dorm-flow__node--ok">
      <span class="dorm-flow__kicker">3 · Decision</span>
      <span class="dorm-flow__title">All SQL arms tested?</span>
      <span class="dorm-flow__desc">Compare against <code>--pgdorm-sql-cov-fail-under</code></span>
    </div>
  </div>
  <div class="dorm-flow__branches">
    <div class="dorm-flow__branch">
      <span class="dorm-flow__tag dorm-flow__tag--warn">No → Loop back to step 1</span>
      <span class="dorm-flow__title">Add test case targeting missed arm</span>
      <span class="dorm-flow__desc">Cover the missing <code>WHERE</code>, <code>CASE</code>, <code>JOIN</code>, or <code>ON CONFLICT</code> branch and re-run.</span>
    </div>
    <div class="dorm-flow__branch">
      <span class="dorm-flow__tag dorm-flow__tag--ok">Yes → Pass</span>
      <span class="dorm-flow__title">Green CI floor</span>
      <span class="dorm-flow__desc">Every SQL branch verified inside live PostgreSQL.</span>
    </div>
  </div>
</div>

### Standard CI & IDE export formats

`SqlCoverageReport` exports directly to four zero-dependency formats (via `to_json()`, `to_lcov()`, `to_cobertura()`, `to_codequality()`, `--pgdorm-sql-cov-report=...`, or `tools/sql_cov_combine.py`):

| Format | CLI spec | Primary consumers |
| :--- | :--- | :--- |
| **JSON** | `json:<path>` | `tools/sql_cov_combine.py`, `pytest-xdist` merging, coding agents (`schema_version: 1`, repo-relative POSIX paths) |
| **LCOV** | `lcov:<path>` | VS Code *Coverage Gutters* (yellow partial-branch gutters via `BRDA:`), Codecov, `genhtml` |
| **Cobertura XML** | `cobertura:<path>` | Strict `coverage-04.dtd` (`<conditions>` with `jump`/`switch` types) for GitLab MR widgets, Jenkins, Azure DevOps |
| **GitLab Code Quality** | `codequality:<path>` | GitLab Free inline MR diff annotations (`artifacts:reports:codequality`) highlighting missed SQL branches even when Python line coverage is green |

### Compact JSON report format

The JSON artifact written by `--pgdorm-sql-cov-report=json:artifacts/sql-cov.json` is versioned (`schema_version: 1`) and self-describing, making it straightforward to parse in CI annotations or agent loops:

```json title="artifacts/sql-cov.json (excerpt)"
{
  "schema_version": 1,
  "root": "/workspace/myapp",
  "summary": {
    "total_branches": 22,
    "covered_branches": 18,
    "missed_branches": 4,
    "coverage_pct": 81.81818181818183,
    "total_queries": 6,
    "branchless_queries": 1,
    "unprobeable_queries": 1,
    "probe_error_queries": 0
  },
  "queries": [
    {
      "shape_hash": "8a3f9c2e1b04d7a1",
      "op_tag": "desk.guest_branch_summary",
      "callsites": [{ "file": "myapp/guests.py", "line": 42, "function": "list_guests" }],
      "branches": [
        {
          "branch_id": "b0:case_arm:when[0]",
          "kind": "case_arm",
          "outcome": "when[0]",
          "sql_fragment": "peanut_points >= $1",
          "description": "CASE WHEN[0] `peanut_points >= $1` taken",
          "decision_id": 0
        }
      ],
      "hit_mask_hex": "1bff",
      "hit_counts": [4, 2, 0],
      "executions": 4,
      "covered_count": 10,
      "total_count": 13,
      "coverage_pct": 76.92307692307693
    }
  ],
  "unprobeable_queries": [
    {
      "shape_hash": "c91e04b722f0a118",
      "op_tag": null,
      "reason": "writable_cte",
      "callsites": [{ "file": "myapp/audit.py", "line": 31, "function": "archive_and_prune" }]
    }
  ],
  "probe_error_queries": []
}
```

### GitHub Actions

For a single job, run `pytest -n auto` directly with `--pgdorm-sql-cov-fail-under=90`. When your suite splits across direct PostgreSQL and PgBouncer transaction-pooling jobs, upload each JSON shard and enforce the combined floor in a merge job with `SqlCoverageReport.merge_json_files(...)`:

```yaml title=".github/workflows/sql-coverage.yml"
name: SQL branch coverage
on: [push, pull_request]

jobs:
  # Single-job fast gate (xdist workers merge automatically on the pytest controller)
  sql-cov-single:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - run: |
          uv run pytest -n auto \
            --pgdorm-sql-cov \
            --pgdorm-sql-cov-source=myapp \
            --pgdorm-sql-cov-fail-under=90 \
            --pgdorm-sql-cov-report=term-missing \
            --pgdorm-sql-cov-report=json:artifacts/sql-cov.json
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: sql-cov-single
          path: artifacts/sql-cov.json

  # Multi-job matrix: collect direct PG + PgBouncer shards, then enforce one merged floor
  sql-cov-matrix:
    runs-on: ubuntu-latest
    strategy:
      fail-fast: false
      matrix:
        include:
          - name: direct
            extra_args: ""
          - name: pgbouncer
            extra_args: "--pgbouncer"
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - run: |
          uv run pytest -n auto ${{ matrix.extra_args }} \
            --pgdorm-sql-cov \
            --pgdorm-sql-cov-source=myapp \
            --pgdorm-sql-cov-report=json:artifacts/sql-cov-${{ matrix.name }}.json
      - uses: actions/upload-artifact@v4
        with:
          name: sql-cov-${{ matrix.name }}
          path: artifacts/sql-cov-${{ matrix.name }}.json

  sql-cov-merge:
    needs: sql-cov-matrix
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - uses: actions/download-artifact@v4
        with:
          pattern: sql-cov-*
          merge-multiple: true
          path: artifacts
      - run: |
          uv run python -c "
          from pathlib import Path
          from pgdorm.testing import SqlCoverageReport
          report = SqlCoverageReport.merge_json_files(sorted(Path('artifacts').glob('sql-cov-*.json')))
          print(report.format_term(show_missing=True))
          report.assert_min_coverage(90.0)
          "
```

### GitLab CI

The same single-job and multi-job matrix merge pattern in `.gitlab-ci.yml`:

```yaml title=".gitlab-ci.yml"
stages:
  - test
  - verify

sql-cov-single:
  stage: test
  script:
    - >
      uv run pytest -n auto
      --pgdorm-sql-cov
      --pgdorm-sql-cov-source=myapp
      --pgdorm-sql-cov-fail-under=90
      --pgdorm-sql-cov-report=term-missing
      --pgdorm-sql-cov-report=json:artifacts/sql-cov.json
  artifacts:
    when: always
    paths:
      - artifacts/sql-cov.json

sql-cov-direct:
  stage: test
  script:
    - >
      uv run pytest -n auto
      --pgdorm-sql-cov
      --pgdorm-sql-cov-source=myapp
      --pgdorm-sql-cov-report=json:artifacts/sql-cov-direct.json
  artifacts:
    paths:
      - artifacts/sql-cov-direct.json

sql-cov-pgbouncer:
  stage: test
  script:
    - >
      uv run pytest -n auto --pgbouncer
      --pgdorm-sql-cov
      --pgdorm-sql-cov-source=myapp
      --pgdorm-sql-cov-report=json:artifacts/sql-cov-pgbouncer.json
  artifacts:
    paths:
      - artifacts/sql-cov-pgbouncer.json

sql-cov-merge:
  stage: verify
  needs: [sql-cov-direct, sql-cov-pgbouncer]
  script:
    - >
      uv run python -c "
      from pgdorm.testing import SqlCoverageReport;
      report = SqlCoverageReport.merge_json_files([
          'artifacts/sql-cov-direct.json',
          'artifacts/sql-cov-pgbouncer.json',
      ]);
      print(report.format_term(show_missing=True));
      report.assert_min_coverage(90.0)
      "
```

---

## Live wire transcript

Why does the live wire transcript below show **only** the application SQL statements while coverage probes ran against PostgreSQL on every single query?

`pgdorm-wire` interleaves each unnamed shadow probe inside a self-healing `SAVEPOINT _pgdorm_cov` frame in the **same 1-RTT pipeline `Sync` batch**, then marks wrapper and probe frames non-visible (`SlotKind::is_visible() == false`) before firing telemetry hooks:

| What crosses the PostgreSQL TCP socket (1 `Sync` / 1 RTT) | What `pool.trace()`, `TelemetryHook`, and `examples/__wire__/` observe |
| :--- | :--- |
| `BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;` *(invisible wrapper)* | *(omitted)* |
| `SAVEPOINT _pgdorm_cov;` *(invisible)* | *(omitted)* |
| Unnamed shadow probe `SELECT ARRAY[count(*) FILTER (WHERE ...) > 0, ...] FROM desk.guest;` *(invisible, uncached)* | *(omitted)* |
| `RELEASE SAVEPOINT _pgdorm_cov;` *(invisible)* | *(omitted)* |
| Application query (`SELECT guest_id, ... /* op:desk.guest_branch_summary */;`) | **Recorded** (`tr.rtts == 1`, `tr.statement_count == 1`) |
| `COMMIT;` *(invisible wrapper)* | *(omitted)* |

```sql title="Inside 1 Sync / 1 RTT on the TCP socket (round trip 1 with --pgdorm-sql-cov active)"
-- Invisible standalone snapshot wrapper (read-only queries only):
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
-- Invisible self-healing probe frame (unnamed statement, no /* op:... */ tag):
SAVEPOINT _pgdorm_cov;
SELECT ARRAY[
  count(*) FILTER (WHERE (country = $1 OR peanut_points >= $2) IS TRUE) > 0,
  count(*) FILTER (WHERE (country = $1 OR peanut_points >= $2) IS NOT TRUE) > 0,
  count(*) FILTER (WHERE CASE WHEN (country = $1 OR peanut_points >= $2) IS TRUE
                              THEN (peanut_points >= $3) IS TRUE ELSE false END) > 0
  -- ...one 2-valued short-circuit-safe boolean per static AST branch
]
FROM desk.guest;
RELEASE SAVEPOINT _pgdorm_cov;
-- Visible application query (the only statement delivered to pool.trace() & TelemetryHook):
SELECT guest_id, CASE WHEN peanut_points >= $1 THEN $2 ELSE $3 END,
       coalesce(phone, $4), nullif(country, $5)
FROM desk.guest
WHERE country = $6 OR peanut_points >= $7
ORDER BY guest_id ASC
/* op:desk.guest_branch_summary */;
COMMIT;
```

Because `TelemetryHook` receives only visible user slots, `pool.trace()` round-trip assertions (`assert tr.rtts == 1`), `PoolCounters`, prepared-statement caches, and the live wire transcript captured below stay 100% undisturbed:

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
  phone = EXCLUDED.phone,
  country = EXCLUDED.country,
  birth_date = EXCLUDED.birth_date,
  loyalty_tier_type_id = EXCLUDED.loyalty_tier_type_id,
  peanut_points = EXCLUDED.peanut_points,
  reinforced_floor = EXCLUDED.reinforced_floor,
  extra_peanuts = EXCLUDED.extra_peanuts,
  mud_bath_access = EXCLUDED.mud_bath_access,
  pillow = EXCLUDED.pillow,
  marketing_opt_in = EXCLUDED.marketing_opt_in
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

### Live compiled SQL coverage probes

Expand the live probe transcript captured directly from PostgreSQL during `tests/docs/test_examples.py` (`examples/__probes__/sql_branch_coverage.sql`):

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
  count(*) FILTER (WHERE (country = $1) IS TRUE) > 0, -- [ 3] MISS
  count(*) FILTER (WHERE (country = $1) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE (country = $1) IS NULL) > 0, -- [ 5] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $1) IS NOT TRUE THEN (peanut_points >= $2) IS TRUE ELSE false END) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (country = $1) IS NOT TRUE THEN (peanut_points >= $2) IS FALSE ELSE false END) > 0, -- [ 7] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $1 OR peanut_points >= $2) IS TRUE THEN (peanut_points >= $3) IS TRUE ELSE false END) > 0, -- [ 8] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $1 OR peanut_points >= $2) IS TRUE THEN CASE WHEN (peanut_points >= $3) IS NOT TRUE THEN true ELSE false END ELSE false END) > 0, -- [ 9] HIT
  count(*) FILTER (WHERE CASE WHEN (country = $1 OR peanut_points >= $2) IS TRUE THEN (phone) IS NOT NULL ELSE false END) > 0, -- [10] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $1 OR peanut_points >= $2) IS TRUE THEN CASE WHEN (phone) IS NULL THEN ($4) IS NOT NULL ELSE false END ELSE false END) > 0, -- [11] HIT
  count(*) FILTER (WHERE CASE WHEN (country = $1 OR peanut_points >= $2) IS TRUE THEN ((country) = ($5)) IS TRUE ELSE false END) > 0, -- [12] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $1 OR peanut_points >= $2) IS TRUE THEN ((country) = ($5)) IS NOT TRUE ELSE false END) > 0 -- [13] HIT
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

-- ══ query 3 · examples/sql_branch_coverage.py:81 (prove_dml_upsert_and_read_pool) ══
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
--     phone = EXCLUDED.phone,
--     country = EXCLUDED.country,
--     birth_date = EXCLUDED.birth_date,
--     loyalty_tier_type_id = EXCLUDED.loyalty_tier_type_id,
--     peanut_points = EXCLUDED.peanut_points,
--     reinforced_floor = EXCLUDED.reinforced_floor,
--     extra_peanuts = EXCLUDED.extra_peanuts,
--     mud_bath_access = EXCLUDED.mud_bath_access,
--     pillow = EXCLUDED.pillow,
--     marketing_opt_in = EXCLUDED.marketing_opt_in
--   RETURNING email
--
-- branches (2 total):
--   [ 1] [HIT  1x] on_conflict_outcome:inserted   — ON CONFLICT (email)
--   [ 2] [HIT  1x] on_conflict_outcome:conflicted — ON CONFLICT (email)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_msrc_0 AS (
  SELECT u.email, u.first_name, u.last_name, u.species_type_id, u.phone, u.country, u.birth_date, u.loyalty_tier_type_id, u.peanut_points, u.reinforced_floor, u.extra_peanuts, u.mud_bath_access, u.pillow, u.marketing_opt_in, u._cov_ord
  FROM unnest($1, $2, $3, $4, $5, $6, $7, $4, $8, $9, $9, $9, $5, $9) WITH ORDINALITY AS u(email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, _cov_ord)
),
_cov_mdup_0 AS (
  SELECT s.*, (s.email IS NOT NULL AND row_number() OVER (PARTITION BY s.email ORDER BY s._cov_ord) > 1) AS _cov_dup
  FROM _cov_msrc_0 AS s
),
_cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE NOT ((guest.email IS NOT NULL OR (s._cov_dup) IS TRUE))) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (guest.email IS NOT NULL OR (s._cov_dup) IS TRUE)) > 0 -- [ 2] HIT
  ] AS b
  FROM _cov_mdup_0 AS s
  LEFT JOIN desk.guest AS guest ON guest.email = s.email
)
SELECT _cov_p0.b
FROM _cov_p0;

-- ══ query 5 · examples/sql_branch_coverage.py:120 (prove_dml_upsert_and_read_pool) ══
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
| [← Chapter 7 · The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) | [Postgres CodeGraph →](codegraph.md) |
<!-- /dorm:nav -->

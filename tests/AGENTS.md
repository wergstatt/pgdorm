# tests/AGENTS.md — 4-Tier Zero-Mock Test Pyramid

This guide applies to all tests under `tests/` (`unit/`, `integration/`, `docs/`, `typing/`, `architecture/`).

## Fast Targeted Testing

Use `pgdorm-codegraph test` or `tools/impact.py` to run only the tests affected by your changes:

```bash
# Selective pytest from current diff (note jj uses main@origin):
uv run --no-sync pgdorm-codegraph test --from main@origin --tier unit
# Or via tools/impact.py (impacted unit tests + scoped ruff + repo_lint):
uv run --no-sync python tools/impact.py --run
# Include impacted live-PG integration tests:
uv run --no-sync python tools/impact.py --run --integration
# Fast non-Docker suite (always pass --snapshot-warn-unused on filtered runs):
uv run --no-sync pytest -m "unit or typing or architecture" --snapshot-warn-unused
```

## Core Testing Invariants

- **Zero mocking & bare-container hermeticity:** `unittest.mock`, `mock`, and `pytest_mock` are AST-forbidden in `tests/`. Unit and integration suites also enforce `trixie-slim` CI subprocess hermeticity (`tools/repo_lint_subproc.py` + `tests/test_support/hermetic.py`): never spawn `git`, `jj`, `dot`, `tred`, or `glab` in tests (use `sys.executable` or `#!{sys.executable}` shims in `tmp_path/bin`).
- **Concept-scoped & Dormitory-first (`0` new local-table debt):** Organize tests by domain concept (global `asyncio_mode = "auto"`, no redundant `@pytest.mark.asyncio`). Reuse the shared Elephant Dormitory schema (`examples/schema/` via `tests/test_support/dorm.py`) or `tests/test_support/{model_fixtures,rbac_fixtures,external_fk_fixtures}.py` (public facades only per `test_layers.py`); never declare `pgd.Table`/`pgd.TypeTable` subclasses (even `temp=OnCommit.DROP`) in tests outside negative `with pytest.raises(...)` blocks or `@pytest.mark.negative_guardrail` tests (`[test_local_tables]` in `tools/archmap/budget.toml` only shrinks — check with `pytest tests/architecture/test_{layers,archmap}.py`). Grow the Dormitory through `examples/_features.py` when new schema shapes are needed.
- **File size budget (`<= 800` LOC / `<= 46,080` bytes):** Keep test files focused by domain concept so `pgdorm-codegraph affected`, `pgdorm-codegraph test`, and parallel workers stay fast and conflict-free. Note that `dorm:test-code` markers in `docs/**/*.md` pin exact test file paths — update doc markers if renaming/moving referenced tests.
- **Local PostgreSQL providers, isolation & wire assertions:**
  - When no `--dsn` / `PGDORM_TEST_DSN` is passed, `pgdorm.testing` resolves PostgreSQL in order: **`native` (`NativePgCluster`, APFS `cp -c` clone in ~40–80 ms, `FileLock` xdist-shared) -> `warm-docker` -> `ephemeral-testcontainers`** (override via `PGDORM_TEST_BACKEND=auto|native|docker`; never touch host PG on `localhost:5432`).
  - Per-test database cloning uses `CREATE DATABASE ... TEMPLATE ... STRATEGY = FILE_COPY` over a reused session `admin_pool`; `make_db_fixtures(...)` supports `isolation="template"`, `"reset"`, and `"rollback"` (single-connection rollback for fast pure-CRUD suites; rejects `CONCURRENTLY` / `LISTEN`/`NOTIFY`).
  - Assert wire budgets with `async with assert_wire(pool, rtts=1, ...) as tr:` (and pin PG 19 `EXPLAIN` snapshots in `tests/integration/plans/test_plans.py`). Default runs target `--pg=19`; pass `--pg=18,19` and `--pgbouncer` for full matrix. Tests opening `DualPool.connect(tx_dsn, direct_dsn)` under `--pgbouncer` must derive `direct_dsn` from `pg_info.admin_dsn` (not `TestDB.dsn`). Keep `tests/README.md` synced (`--check-readmes`).
- **3 Live-PG Hypothesis Oracles:** `tests/integration/query/test_expr_oracle_property.py`, `tests/integration/query/test_json_and_algebra_oracle_property.py`, and `tests/integration/query/test_relational_oracle.py` fuzz expressions, JSON/algebra equivalence, and relational query invariants directly against live PostgreSQL.
- **Free-threaded `3.15t` on macOS:** Run `python -m pytest` with `DYLD_FALLBACK_LIBRARY_PATH` pointing at Homebrew `libpq` so pure `psycopg` locates system `libpq`.

## Coverage, Zero-Skip & Architecture Gates

- **Zero skipped, zero xfailed:** Full runs enforce `0` skipped and `0` xfailed across all tiers.
- **Python coverage (`100.00%` stmt + branch):** `pytest -m unit --cov --cov-config=.coveragerc.unit --cov-branch --cov-fail-under=100` (and combined `pytest-docs` + `pytest-unit` + `pytest-integration` -> `coverage combine` -> `100.00%` statement + branch coverage).
- **SQL AST branch coverage (`100.00%`):** `pytest-docs`, `pytest-integration`, and `pytest-pgbouncer` run with `--pgdorm-sql-cov --pgdorm-sql-cov-source=pgdorm` and combine via `tools/sql_cov_combine.py --fail-on-unprobeable`. For `A | B` (`OR`) SQL predicates, supply rows satisfying `A`, `(NOT A) AND B`, and `NOT (A OR B)` so right-hand short-circuit probes are covered.
- **Architecture, typing & migration closed-world suites (`tests/architecture/` + migrations):** `test_archmap.py`, `test_layers.py`, `test_invariants.py`, `test_typing_invariants.py` (Four-Wall typing incentives, `getattr_calls` ratchet, `py.typed`, facade `__all__`), `test_runtime_parity.py` (handle signature & option-dataclass parity), `test_ci_parity.py`, `test_packaging.py`, `test_readme.py`, `tests/typing/test_pyright_surface.py` (verified with `ty`, `basedpyright`, and `mypy --strict`), plus `tests/integration/migrations/test_roundtrip_invariant.py` & `tests/unit/migrate/test_snapshot_field_reflection.py` (6-hop closed-world migration roundtrip).

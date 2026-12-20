# tests/AGENTS.md — 4-Tier Zero-Mock Test Pyramid

This guide applies to all tests under `tests/` (`unit/`, `integration/`, `docs/`, `typing/`, `architecture/`).

## Fast Targeted Testing

Use `tools/impact.py` to find and run only the tests affected by your changes:

```bash
uv run --no-sync python tools/impact.py --run
# Include impacted live-PG integration tests:
uv run --no-sync python tools/impact.py --run --integration
# Fast non-Docker suite:
uv run --no-sync pytest -m "unit or typing or architecture" --snapshot-warn-unused
```

## Core Testing Invariants

- **Zero mocking & bare-container hermeticity:** `unittest.mock`, `mock`, and `pytest_mock` are AST-forbidden in `tests/`. Unit and integration suites also enforce `trixie-slim` CI subprocess hermeticity (`tools/repo_lint_subproc.py` + `tests/test_support/hermetic.py`): never spawn `git`, `jj`, `dot`, `tred`, `cargo`, or `glab` in tests (use `sys.executable` or `#!{sys.executable}` shims in `tmp_path/bin`). The only sanctioned fault injector is the loopback `TcpListener` in `crates/pgdorm-wire/tests/`.
- **Concept-scoped & Dormitory-first:** Organize tests by domain concept (global `asyncio_mode = "auto"`, no redundant `@pytest.mark.asyncio`). Reuse the shared Elephant Dormitory schema (`examples/schema.py` via `tests/test_support/dorm.py`) or `tests/test_support/model_fixtures.py` (which uses public facades only per `test_layers.py`); never declare `pg.Table`/`pg.TypeTable` in tests outside negative `with pytest.raises(...)` blocks or `@pytest.mark.negative_guardrail` tests (`[test_local_tables]` in `tools/archmap/budget.toml` only shrinks). Grow the Dormitory through `examples/_features.py` when new schema shapes are needed.
- **Keep test files focused (`<= 800` LOC / `<= 46,080` bytes; target `<= 450` LOC):** Smaller concept-scoped files keep `pgdorm-codegraph affected`, `tools/impact.py`, and targeted `pytest` loops fast and avoid parallel worker merge conflicts. Note that `dorm:test-code` markers in `docs/**/*.md` pin exact test file paths — update doc markers if renaming/moving referenced tests.
- **Containers, fixtures & planner proofs:** Use `pgdorm.testing.postgres_container(...).get_connection_url()` / `make_db_fixtures(...)` and native wire DDL (`create_database(..., template=)` / `drop_database(..., force=True)`) instead of `psql` subprocesses. Default runs target `--pg=19`; pass `--pg=18,19` and `--pgbouncer` for full matrix. Pin PG 19 `EXPLAIN` snapshots in `tests/integration/plans/test_plans.py`, enforce `assert tr.rtts == 1`, and keep `tests/README.md` synced (`--check-readmes`).

## Coverage & Architecture Gates

- **Pure Python unit:** `pytest -m unit --cov --cov-config=.coveragerc.unit --cov-branch --cov-fail-under=100`
- **Combined Python:** `pytest-docs` + `pytest-unit` + `pytest-integration` -> `coverage combine` -> `100%` branch coverage.
- **SQL AST branch coverage (`100%`):** `pytest-docs`, `pytest-integration`, and `pytest-pgbouncer` run with `--pgdorm-sql-cov --pgdorm-sql-cov-source=pgdorm` and combine via `tools/sql_cov_combine.py --fail-on-unprobeable`. For `A | B` (`OR`) SQL predicates, supply rows satisfying `A`, `(NOT A) AND B`, and `NOT (A OR B)` so right-hand short-circuit probes are covered.
- **Architecture suites (`tests/architecture/`):** `test_archmap.py`, `test_layers.py`, `test_invariants.py`, `test_typing_invariants.py`, `test_ci_parity.py`, `test_packaging.py`, `test_readme.py`.

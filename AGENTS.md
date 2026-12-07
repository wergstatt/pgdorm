# AGENTS.md — `pgdorm` Engineering Principles & Conventions

## Welcome & Daily Loop (For Contributors & Agents)

`pgdorm` pairs a typed Python 3.15+ ORM surface with a compiled Rust core (`pgdorm-ir`, `pgdorm-compiler`, `pgdorm-wire`, `pgdorm-py`) targeting PostgreSQL 18+.

```
Python user code (model/, query/, runtime/)
  └─▶ #[derive(FromPyObject)] FFI specs (pgdorm-py, <= 8 args)
        └─▶ AST -> deterministic SQL + ShapeHash (pgdorm-compiler, SqlWriter)
              └─▶ 1-RTT PG v3 binary wire pipeline + Arrow COPY (pgdorm-wire)
                    └─▶ Slot/JSON/Arrow hydration back to Python (hydrate.rs)
```

| Where | What lives there |
| :--- | :--- |
| `python/pgdorm/` | Strictly layered facades: `_pgdorm` <- `model/` <- `query/` <- `runtime/` <- `migrate/` <- `typing` <- `pgdorm` <- `testing` |
| `crates/` | `pgdorm-ir` (schema/types/ERD/errors), `pgdorm-compiler` (`SqlWriter`, AST, DDL/DML/SELECT), `pgdorm-wire` (Tokio PG v3), `pgdorm-py` (PyO3 `abi3t-py315`) |
| `tests/` | 4-tier pyramid (0-mock): `unit/`, `integration/` (live PG 18/19 & PgBouncer), `docs/`, `typing/`, `architecture/` |
| `tools/` & `bench/` | `docsgen/`, `archmap/` (architecture maps + budget ratchet), `sync.py`, `repo_lint.py`, `release.py`, `repo_hygiene.py`, 8-ORM benchmark & regression suite |
| `examples/` & `docs/` | Executable *Elephant Dormitory* tutorials (`examples/<slug>.py` + `__wire__/`), `docs/cookbook/` recipes, and MkDocs site |

**Fast local commands (0 Docker, ~5s):**
- Rebuild the editable Rust extension (Homebrew `rustup` before `~/.cargo/bin`):
  `PATH="/opt/homebrew/opt/rustup/bin:$PATH" uv run --no-sync maturin develop`
- Always pass `--no-sync` to `uv run` after `maturin develop` so `uv` does not replace the editable extension.
- Sync generated artifacts in topological order:
  `uv run --no-sync python tools/sync.py` (`--fast` default, 0 Docker: `gen-erds` -> `docsgen sync` -> `tests/README.md` -> `archmap update`; pass `--live` to refresh PG 19 examples/plans/onboarding snapshots first).
- Run single-pass AST repo lint (subprocess allowlist & Python 3.15 invariants, ~0.8s):
  `uv run --no-sync python tools/repo_lint.py`
- Run fast unit, typing, and architecture checks (`--snapshot-warn-unused` avoids syrupy failing on unselected integration snapshots):
  `uv run --no-sync pytest -m "unit or typing or architecture" --snapshot-warn-unused`
- Run Ruff only on code directories (`python tests examples tools bench`) — bare `ruff format` touches fenced code inside `docs/**/*.md` and trips `docsgen check`.
- Run `ty` with the explicit target list in `.pre-commit-config.yaml` (so optional `[dependency-groups] bench` peer ORMs stay out of the default `dev` check).
- Run `jj status && uv run --no-sync pre-commit run --all-files` before every commit.

---

## Core Architecture

- **100% PostgreSQL 18+**: Baseline is `server_version_num >= 180_000`; PG 19+ features (`>= 190_000`) are additive and capability-gated before hitting the wire.
- **Zero raw SQL execution**: `pgdorm` forbids public raw SQL execution (`query_raw`, `execute_raw`, `pg.sql`, `pg.raw`, `pg.RunSql` do not exist; AST-enforced). Express all queries, catalog introspection, scalar expressions (`pg.select_expr`, `pg.func`, `pg.cast`, `pg.lit`), recursive CTEs, and migrations through typed Python ORM primitives and Rust AST builders.
- **1-RTT & constant SQL shape invariants**:
  - Emit `= ANY($1)` (never variable-length `IN ($1, ..., $N)`) so PostgreSQL plans and caches **one** prepared statement per shape.
  - Bulk-insert via `UNNEST(...) WITH ORDINALITY ORDER BY u.ord`.
  - Fuse lazy `BEGIN`, transaction-scoped `set_config(..., true)` (RLS / pooler `search_path`), `pg_temp` staging (`ON COMMIT DELETE ROWS` with per-connection init tracking on direct pools, `ON COMMIT DROP` on transaction poolers), and `COMMIT` into single-`Sync` pipelines.
  - **PgBouncer / transaction-pooling hygiene**: `Pool.connect(..., pool_mode=pg.enums.PoolMode.TRANSACTION)` omits startup `options` (`08P01`), rejects `on_commit=pg.enums.OnCommit.DELETE_ROWS`, and supports `prepared_statements=False` (unnamed `""` statements).
  - Send `Execute { max_rows: 0 }` (preserves parallel query workers) and eager `Close(Portal)` before `Sync`.
- **Set-oriented `pg_temp` data exchange (`temp=True` + `pipe.stage(...)`)**: Prefer ephemeral `pg_temp` staging tables (`pg.Table(..., temp=True, on_commit=pg.enums.OnCommit.DROP)` or `DELETE_ROWS` on direct pools) populated via `pipe.stage(..., index_on=..., analyze=True)` and fused with set-oriented `MERGE` / `UPDATE ... FROM` / `INSERT ... SELECT` inside a single 1-RTT transaction pipeline rather than chatty row-by-row loops.
- **Canonical SQL formatting**: Clause-per-line uppercase keywords and types, lowercase function calls (`count(*)`, `coalesce(...)`, `cast(x AS INTEGER)`, `extract(HOUR FROM ...)`), 2-space indent for >3-column projections / multi-field `SET` / `MERGE` arms, and optional trailing `\n/* op:<area>.<op> */` when `.tag(...)` is set.
- **Schema & Join Defaults**:
  - **Strict 1-to-1 table naming**: Derived from class name in singular `snake_case` (`OrderItem` -> `"order_item"`). Explicit `name="..."` overrides are forbidden (`SchemaLintError`).
  - **Disjoint `TypeTable` namespace**: `pg.TypeTable` subclasses must end with `Type` (`_type`); regular `pg.Table` subclasses cannot. User tables cannot target `_pgdorm`.
  - **Schema-set uniqueness (`validate_schema_set`)**: `Registry.freeze()`, `Pool.create_all()`, `snapshot_from_tables()`, and `to_svg_erd()` reject duplicate physical tables, index names across a schema, `TypeTable` enum mappings, per-table constraint names, and CTI parent collisions.
  - **Own-PK hygiene**: Every permanent table declares `<table_name>_id` (`SchemaLintError`, with PG-mandated exemptions for `temp=True`, `TemporalPrimaryKey`, `partition_by`, and CTI shared-PK subtypes). Entity `Col[int]` PKs default to `BIGINT` (`int8`); `TypeTable` / `IntEnum` lookup PKs default to `INTEGER` (`int4`) with unique `code`. String discriminators are forbidden.
  - `auto_index_fk = True` with leftmost-prefix deduplication; `JOIN ... USING (...)` on symmetric FK names, `ON` for role-named FKs; fail via `JoinLintError` on ambiguous FKs, violated `require_using=True`, or unindexed FKs without `.allow_seq_scan(reason=...)`.
- **Lean surface & error contracts**:
  - Telemetry uses `TelemetryHook` + `set_telemetry` directly (no built-in OTel/logging adapters). Keep public subpackage `__all__` sorted (RUF022) and `pgdorm.typing` strictly typed protocols/aliases/classes (no runtime helper functions).
  - Query/DML validation errors raise `QueryBuildError`; `.one()` / `.one_or_none()` raise `NoResultError` / `MultipleResultsError`; schema linting raises `SchemaLintError`.

---

## Code Style, Typing & Module Hygiene

- **Python 3.15+ native**:
  - Do **not** add `from __future__ import annotations` (PEP 649 is native; AST-enforced repo-wide).
  - Use `lazy import` / `lazy from` (PEP 810) to keep cold-start lean (`pydantic` stays unloaded on `import pgdorm`), PEP 695 `type X = ...` for all type aliases, built-in `frozendict` for static module-level lookup tables, `@typing.disjoint_base` (PEP 800), and slot-backed `pg.Table` models (`__slots__`, zero `__dict__`).
  - All `@dataclass` models in `pgdorm`, `tools/`, and `bench/` must set `frozen=True, kw_only=True, slots=True`, and multi-field cloning (`>= 4` `self.*` kwargs) must use `dataclasses.replace(self, ...)` (AST-enforced).
  - Co-locate `MigrationOp` behavior methods on the op dataclasses rather than duplicating cross-file `match` dispatch.
- **Typing & stub discipline (`ty --error unused-ignore-comment`)**:
  - Every `typing.Any` reference and `typing.cast(...)` in `python/pgdorm/` must carry `# typing-boundary: <reason>` on the call/preceding line (`cast` count is ratcheted).
  - Use `# ty: ignore[...]` directly; legacy `# type: ignore[...]` comments are forbidden.
  - `_pgdorm.pyi` must contain zero `Any`, zero dead unreferenced public symbols, and exact field parity with `model/*.py` `*IrSpec` dataclasses.
  - Keep FFI boundary calls (`_pgdorm` / `Rust*`) at `<= 8` args+kwargs using `#[derive(FromPyObject)]` spec structs; note `_WriteExecutor` uses 1-line `all`/`one`/etc. overrides strictly to widen `ReadQuery` to `Executable` for `ty` (never duplicate execution bodies).
- **Ruff & repo-wide style (`pyproject.toml`)**:
  - `select = ["ALL"]` with a documented `ignore` list (formatter conflicts `COM812`/`ISC001`, docstrings `D`, copyright `CPY`, architecture conflicts `TC`/`FA`/`C901`, and opinionated/noisy rules) plus scoped `per-file-ignores` (`PT` applies to pytest suites under `tests/` and `tools/test_*.py`; `T201`/`INP001`/`S*` are enforced strictly on `python/**`). Relative imports (`TID252`) are banned everywhere.
  - Never import `_`-prefixed helpers across modules in `tools/` or `bench/`; promote shared helpers to public names.
- **Minimal comments**: Skip boilerplate docstrings; comment *why*, non-obvious invariants, or PostgreSQL protocol/planner quirks.
- **Timeless domain essence (zero process/issue artifacts)**: Code, modules, tests, schemas, and comments must express the timeless PostgreSQL or domain concept, never conversation history, implementation waves (`wave2`, `w3`), backlog priorities (`p0`), ticket/MR numbers (`Issue #10`, `bug_33`), or generic `*_fixes` / `*_bugs` grab-bags (AST-enforced); historical "why" and issue links belong in commit messages and MR descriptions.
- **Rust discipline (`Cargo.toml` + `clippy.toml`)**:
  - Workspace denies `unused_crate_dependencies`, `clippy::disallowed_types` (`std::sync::Mutex` -> use `parking_lot::Mutex`), `format_push_string`, `unwrap_used`, `too_many_arguments`, `cognitive_complexity`, and `too_many_lines` (>100 lines; test targets exempt at crate roots).
  - Centralize SQL identifier quoting/clamping in `pgdorm_ir::{quote_ident, push_quoted_ident, clamp_pg_ident}` (`SqlWriter` + `itoa` for SQL emission), and return typed `thiserror::Error` enums (`IrError`, `WireError`) at crate boundaries rather than `Result<_, String>`.
- **Complexity, Parameter & Layer Budgets (`tools/archmap/budget.toml`)**:
  - Target `<= 8` non-`self`/`cls` parameters per Python function (`function_args = 8`, matching Ruff `PLR0913`) and cognitive complexity `<= 15` per Python function (`complexipy`). Existing overruns are grandfathered and may only shrink; never pass `--accept-new-debt` without explicit justification.
  - Python subpackages (`_pgdorm` <- `model/` <- `query/` <- `runtime/` <- `migrate/` <- `typing` <- `pgdorm` <- `testing`) enforce facade-only cross-package imports, acyclic siblings (`import-linter` contracts in `pyproject.toml`), `_`-prefixed private modules, no ancestor facade imports, and zero `if TYPE_CHECKING:` blocks.

---

## Testing Architecture (4-Tier Pyramid & Zero Mocking)

- **Zero mocking**: `unittest.mock`, `mock`, and `pytest_mock` are AST-forbidden in `tests/`. The only sanctioned fault injector is the loopback `TcpListener` in `crates/pgdorm-wire/tests/protocol_faults.rs`.
- **Concept-scoped, single-responsibility tests**: Organize unit and integration tests by domain concept rather than change history, fold regression proofs into topical suites, and rely on global `asyncio_mode = "auto"` without redundant `@pytest.mark.asyncio` decorators.
- **Dormitory first ("lifting all boats")**: Every unit and integration test uses the one Elephant Dormitory schema (`examples/schema.py`, imported via `tests/test_support/dorm.py`).
  - Do not declare `pg.Table` / `pg.TypeTable` classes in tests. The only exception is a negative schema-rule test, where the class sits lexically inside `with pytest.raises(...)`. Row models for `.into(...)` are plain classes, not tables, and stay local.
  - When a test needs something the Dormitory lacks, grow the Dormitory through the story: a table with a story reason in a chapter or field note, plus a `FEATURES` ledger owner (`examples/_features.py`). Its ERDs, `dorm:` docs regions and wire transcripts then regenerate, so a coverage gap refreshes tests and docs together.
  - Legacy local tables are counted per file in `[test_local_tables]` of `tools/archmap/budget.toml` (checked by `tests/architecture/test_archmap.py`). The count only shrinks; never pass `--accept-new-debt` to grow it.
- **Single-source container & Domain fixtures (`tests/test_support/`)**:
  - Use `pgdorm.testing.postgres_container(...)` / `PG18_IMAGE` (lazy PEP 810 `testcontainers` import) instead of duplicating `PostgresContainer("postgres:18-alpine", ...)` in new harnesses, and use native wire DDL (`Pool.create_database(..., template=)` / `Pool.drop_database(..., force=True)`) instead of `psql` subprocesses for scratch database cloning and teardown.
  - Never put test-only hacks in `examples/schema.py`; a Dormitory table needs a story reason. Re-export through `tests/test_support/dorm.py`.
  - Fixtures: `dorm_seeded` (worker read-only), `dorm_db` (worker writable with 1-RTT pipelined `DELETE` reset), `pg_db` (per-test `t_<hex>` schema).
  - Markers: `@pytest.mark.pg("==18" | ">=19" | "==19")`, `@pytest.mark.pool_mode("direct" | "transaction")`. Default local runs and `pre-push` target `--pg=19` (while CI also runs a lightweight `integration-pg18-smoke` job); pass `--pg=18,19` and `--pgbouncer` for full matrix.
- **Planner proofs & README map**: Pin canonical PG 19 `EXPLAIN` snapshots in `tests/integration/plans/test_plans.py` + `.ambr`, keep explicit `assert tr.rtts == 1` budgets, and maintain only `tests/README.md` (`--update-readmes` / `--check-readmes`).
- **Architecture test modules (`tests/architecture/`)**:
  - `test_archmap.py`: `import-linter` contracts, `budget.toml` size/complexity ratchet, snapshot/diagram freshness.
  - `test_layers.py`: subpackage `_`-prefix layout, acyclic imports, zero `if TYPE_CHECKING:`, test-tree isolation.
  - `test_invariants.py`: zero mocking, zero raw SQL API/DDL strings, `@dataclass` hygiene, `dataclasses.replace`, typed `_cli/` (no `getattr`), FFI arity `<= 8`, `Read*`/`_WriteExecutor` boundaries, timeless domain naming (no process/issue artifacts), no redundant `@pytest.mark.asyncio`, no dead `#[test]` in excluded `pgdorm-py`, and no `#[cfg(not(coverage))]` / `#[coverage(off)]` suppression attributes.
  - `test_typing_invariants.py`: `_pgdorm.pyi` no-`Any`/no-dead-stubs/`*IrSpec` parity, `# typing-boundary:` on `Any`/`cast`, `# ty: ignore` parity, sorted `__all__` & pure-type `pgdorm.typing`.
  - `test_ci_parity.py`: zero `from __future__ import annotations`, `.gitlab-ci.yml` / `.pre-commit-config.yaml` / `tools/verify_tasks.py` parity (typecheck, PgBouncer, dist smoke, Rust coverage).
  - `test_readme.py`: `tests/README.md` generator & verification.
- **Coverage gates (Docs-First Python 100% + Two-Layer Rust)**:
  - Pure Python unit gate: `pytest -m unit --cov --cov-config=.coveragerc.unit --cov-branch --cov-fail-under=100`
  - Docs-anchored combined Python gate: run `pytest -m docs` (ratcheted by `[limits].docs_branch_cov` in `tools/archmap/budget.toml`) + `pytest -n 4 -m "not docs"` with `--cov=pgdorm --cov-branch`, then `coverage combine` + `coverage report --fail-under=100`.
  - Pure Rust gate (pre-commit, pre-push, CI): `uv run --no-sync python tools/rust_cov_check.py --diff-base auto` enforces `[rust_coverage.{lines,regions}]` per-crate floors in `tools/archmap/budget.toml`, `>= 90%` executable-line coverage on added/modified Rust lines (`[limits].rust_diff_cov`), zero newly added 0%-covered Rust source files, and non-lowering of floors in MRs. Use `insta` full-SQL snapshots (`crates/pgdorm-compiler/tests/snapshots/*.snap`, update via `INSTA_UPDATE=always cargo test`) instead of partial `.contains(...)` checks, `proptest` for codec/IR invariants, and `protocol_faults.rs` loopback TCP fault injection for wire state machines.
  - Cross-FFI 4-crate Rust gate (`pre-push`, CI `rust-coverage-combine`): `tools/rust_cov_ffi.py` builds an isolated `-C instrument-coverage` wheel in `target/llvm-cov-ffi`, merges `cargo test` and live-PG 19 `pytest` `.profraw` profiles via `llvm-profdata` + `llvm-cov`, and enforces `[rust_coverage_combined.{lines,regions}]` across all 4 crates (`pgdorm-ir`, `pgdorm-compiler`, `pgdorm-wire`, `pgdorm-py`) without mocking or affecting benchmark/release builds.

---

## Documentation, Architecture Maps & Benchmarks

- **Root `README.md` is strictly human-written**: Agents and `tools/docsgen` must **never** overwrite, expand, or auto-sync `README.md` unless explicitly instructed by the user.
- **The Elephant Dormitory (`docs/`, `docs/cookbook/`, `tools/docsgen/`, `examples/`)**: `tools/docsgen/story.py` is the single source of truth for `mkdocs.yml` nav, story tables, and `examples/README.md`, with stable `examples/<slug>.py` filenames (no numeric prefixes) and standalone recipes in `docs/cookbook/`. Place DDL and fixture seeding in `async def setup(pool)` (executed outside `_WireRecorder` so live wire transcripts show only runtime statements), and include at least one concise 1-line `# <intent>` comment (distinct from `# =>` output assertions) in every exported Cookbook and Story step function (enforced by `docsgen check`). Use `<!-- dorm:... -->` / `<!-- /dorm:... -->` sync regions (`uv run --no-sync python tools/sync.py`), and verify with `docsgen check` (which also enforces `[unreferenced_public_api]` from `tools/archmap/budget.toml` and prose truthfulness lints) + `mkdocs build --strict`.
- **Architecture Maps (`tools/archmap/`, `docs/backstage/architecture.md`)**: `tools/archmap update` renders theme-aware SVGs (`grimp`, `cargo-modules`, `cargo metadata`, Graphviz `tred`+`dot`) and updates `snapshot.json` + `budget.toml` (auto-shrinking `[unreferenced_public_api]` as tutorials cover more symbols) without needing Graphviz in CI (`archmap check --rust` pre-push).
- **Benchmarks (`bench/`, `docs/benchmarks/index.md`)**: 7-ORM x 7-workload subprocess/wire-proxy suite (`[dependency-groups] bench` only) plus 0-flakiness `bench/check.py` regression gate in `pre-push` (`__slots__ <= 450 B/row`, 1-RTT/O(1) SQL, zero-copy Arrow Python heap `<= 64 KiB`). Sync charts via `bench/results.json`.

---

## Toolchain, Hooks & Multi-Workspace VCS (`jj`)

- **Stacked Conventional Commits** in `jj`; keep `main` aligned with the latest clean commit.
- **2-tier `.pre-commit-config.yaml` gates**:
  - **Pre-commit (`pre-commit run --all-files`, ~5s, 0 Docker)**: `ruff check/format`, `ty --error unused-ignore-comment`, `repo_hygiene`, `pytest tools/`, `docsgen check`, `mkdocs build --strict`, `cargo fmt`, `cargo clippy -D warnings`, `cargo test`, `rust-cov-check` (per-crate + diff coverage), `pytest-unit` (100% pure-layer branch coverage).
  - **Pre-push (`pre-commit run --hook-stage pre-push --all-files`)**: All fast gates plus `maturin develop`, `rust-cov-prepare` + `rust-coverage-combine` (4-crate cross-FFI LLVM coverage), `pytest-core` (live PG 19 + 100% branch cov), `pytest-docs`, `archmap check --rust`, `bench.check`, `docs-fresh-db`, and `docs-a11y`.
- **Mandatory Post-Rebase Rule**: `jj` does not run `.git/hooks/pre-commit` or `pre-push` automatically. Never advance `main` or push after a `jj rebase` / `jj duplicate` stack without running the full `pre-push` battery on the rebased commit.
- **Issue & MR tracker**: GitLab (`wergstatt/pgdorm`) via the `glab` CLI.

# AGENTS.md — `pgdorm` Engineering Principles & Conventions

## Core Architecture
- **100% PostgreSQL 18+**: Baseline is `server_version_num >= 180_000`; PG 19+ features (`>= 190_000`) are additive and capability-gated before hitting the wire.
- **Rust core, thin Python surface**: Schema IR (`pgdorm-ir`), SQL compiler (`pgdorm-compiler`), and Tokio PG v3 binary wire client (`pgdorm-wire`) live in Rust; `pgdorm-py` exposes PyO3 `abi3t-py315` bindings (`#[pymodule(gil_used = false)]`) to Python 3.15+ (standard and free-threaded `3.15t`).
- **Vertical slices only**: Never land unused Rust code without an immediate Python API and live PostgreSQL integration test exercising it.
- **1-RTT & constant SQL shape invariants**:
  - Always emit `= ANY($1)` (never variable-length `IN ($1, ..., $N)`) so PostgreSQL parses, plans, and caches **one** prepared statement regardless of list length (PG 18 also squashes `IN` lists in `pg_stat_statements`, while `= ANY($1)` stabilizes protocol-level prepared statements and logs too).
  - Always bulk-insert via `UNNEST(...) WITH ORDINALITY ORDER BY u.ord` (one SQL text, one prepared statement, and one `pg_stat_statements` entry regardless of batch size).
  - Fuse lazy `BEGIN`, transaction-scoped `set_config(..., true)` (RLS), `pg_temp` staging (`ON COMMIT DELETE ROWS` with per-connection init tracking on direct pools, `ON COMMIT DROP` on transaction poolers), and `COMMIT` into single-`Sync` pipelines.
  - **PgBouncer / transaction-pooling hygiene**: `Pool.connect(..., pool_mode="transaction")` omits startup `options` (`08P01`), fails loudly if a staging table uses `on_commit="delete_rows"`, and supports `prepared_statements=False` (unnamed `""` statements) for `max_prepared_statements = 0` proxies.
  - Send `Execute { max_rows: 0 }` (preserves PG parallel query workers) and eager `Close(Portal)` before `Sync`.
- **Schema & Join Defaults**:
  - **Strict 1-to-1 table naming**: Table names are always derived from the class name in singular `snake_case` (`OrderItem` → `"order_item"`). Explicit `name="..."` overrides are forbidden (`SchemaLintError`).
  - **Disjoint `TypeTable` namespace**: `pg.TypeTable` subclasses must end with `Type` (`_type`), while regular `pg.Table` subclasses are forbidden from ending in `Type` (`_type`). User tables cannot target the reserved `_pgdorm` schema.
  - **Schema-set uniqueness (`validate_schema_set`)**: `Registry.freeze()`, `Pool.create_all()`, `snapshot_from_tables()`, and `to_svg_erd()` reject duplicate physical tables, duplicate index names (explicit + auto-FK) across a schema, duplicate `TypeTable` enum mappings, duplicate per-table constraint/index names, and CTI-parent table collisions.
  - **Own-PK hygiene**: Every permanent table — including child and junction/link tables — must declare its own `<table_name>_id` primary key (`SchemaLintError`, with PG-mandated exemptions for `temp=True`, `TemporalPrimaryKey`, `partition_by` requiring `<table_name>_id` + partition cols, CTI shared-PK subtypes, and opt-out `strict_pk=False`); use `pg.Unique(...)` for composite uniqueness.
  - Regular entity `Col[int]` PKs default to `BIGINT` (`int8`), while `pg.TypeTable` / `IntEnum` lookup PKs default to `INTEGER` (`int4`, overridable via `pg.Int2`, `pg.BigInt`, or `UUID`) with an enforced unique `code` column and flexible seeding (`code_fn=` / `codes=`). String discriminators are forbidden: `pg.discriminator(TypeTable.pk)` must always reference a `TypeTable` PK and variants must be members of its enum.
  - `auto_index_fk = True` by default with leftmost-prefix deduplication against PK, column/table `UNIQUE`, and explicit indexes.
  - Auto-emit `JOIN ... USING (...)` whenever FK and referenced columns share symmetric names; fall back to `ON` for role-named FKs; fail loudly via `JoinLintError` on ambiguous FKs, violated `require_using=True`, or unindexed FKs without `.allow_seq_scan(reason=...)`.

## Code Style & Module Hygiene
- **Python 3.15+ native & zero raw SQL**:
  - Do **not** add `from __future__ import annotations` (PEP 649 is native). Use Python 3.15+ primitives directly: `lazy import` / `lazy from` (PEP 810) to keep cold-start lean (`pydantic` stays unloaded on `import pgdorm`), `typing.TypeForm` (PEP 747), built-in `frozendict` (PEP 814), and `@typing.disjoint_base` (PEP 800).
  - **Zero raw SQL execution**: `pgdorm` intentionally forbids public raw SQL execution (`query_raw`, `execute_raw`, `pg.sql`, `pg.raw`, `pg.RunSql` do not exist; AST-enforced in `tests/architecture/test_layers.py`). Express all queries, catalog introspection, scalar expressions (`pg.select_expr`, `pg.func`, `pg.cast`, `pg.lit`), recursive CTEs, and migrations through typed Python ORM primitives.
  - Keep `pg.Table` models slot-backed (`__slots__`, zero `__dict__` bloat) and `ty`-clean with zero `# type: ignore` workarounds in user code (only allowed in negative compile-fail `tests/typing/typecheck_errors.py`).
- **Minimal comments**: Skip boilerplate file-top or class docstrings. Write comments/docstrings only when explaining *why*, a non-obvious invariant, or a PostgreSQL protocol/planner quirk.
- **Focused modules**: Keep source files compact (~150–350 LOC) with clear single responsibilities rather than accumulating monoliths. `tools/archmap/budget.toml` ratchets this (350 lines per Python/Rust file, cognitive complexity 15 per Python function via complexipy): existing overruns are grandfathered at their current size and may only shrink; never grandfather new debt (`--accept-new-debt`) without saying why in the commit.
- **Layered subpackages (`python/pgdorm/`)**: Organize internals into strictly layered public subpackages (`_pgdorm` ← `model/` ← `query/` ← `runtime/` ← `migrate/` ← `typing` ← `pgdorm` ← `testing`) with `_`-prefixed private implementation files, facade-only cross-package imports (through each subpackage's `__init__.py`), zero `if TYPE_CHECKING:` blocks, and zero `Any` in `_pgdorm.pyi`. Layering, facade-only imports and sibling acyclicity are declarative import-linter contracts in `pyproject.toml` (`[tool.importlinter]`, run by `lint-imports` and `tests/architecture/test_archmap.py`); file layout, no-ancestor-facade imports and the remaining invariants are AST checks in `tests/architecture/test_layers.py`. Migrations live under `pgdorm.migrate` (not re-exported on root `pgdorm`), and static typing protocols/aliases live under `pgdorm.typing`.
- **Canonical SQL formatting**: Clause-per-line uppercase keywords, 2-space indent for >3-column projections / multi-field `SET` / `MERGE` arms, and optional trailing `\n/* op:<area>.<op> */` comment when `.tag(...)` is set (trailing so PostgreSQL `pg_stat_statements` preserves the operation tag).

## Testing Architecture (4-Tier Pyramid & Zero Mocking)
- **4-tier test pyramid (`tests/`)**:
  - `tests/unit/` (`-m unit`, **0 Docker**): Fast pure-Python unit tests mirroring `model/`, `query/`, and pure `migrate/`. Enforced at **100% branch coverage** via `.coveragerc.unit`.
  - `tests/integration/` (`-m integration`, live PG 18/19 & PgBouncer): Focused single-behavior suites sharing *The Elephant Dormitory* domain via `tests/test_support/` (plus compact micro-schemas for bespoke features like `codecs/`, `relations/composite/`, `models/grid/`, `migrations/`).
  - `tests/docs/` (`-m docs`): Live PG 18 execution of every `examples/<NNN>_<slug>.py` tutorial script (`# =>` stdout + `examples/__wire__/` transcripts) and `docsgen` checks. Measured separately (`--cov-fail-under=0`) so core coverage never leans on tutorials.
  - `tests/typing/` (`-m typing`) & `tests/architecture/` (`-m architecture`): Positive `assert_type` reveals + dual-checker compile-fail `typecheck_errors.py` (`ty check --error unused-ignore-comment` + `mypy --strict`) + AST layer/zero-raw-SQL/zero-mocking invariants.
- **Zero mocking**: `unittest.mock`, `mock`, and `pytest_mock` are AST-forbidden across all of `tests/`. Pure logic is tested directly in `tests/unit/`; workflows run against real PostgreSQL 18/19. The sole sanctioned network fault-injector is the ephemeral loopback `TcpListener` in `crates/pgdorm-wire/tests/protocol_faults.rs` for TCP splits, mid-stream EOF, and async future cancellation.
- **Shared Elephant Dormitory domain & 3-tier DB isolation (`tests/test_support/`)**:
  - Never add test-only hacks to `examples/schema.py`; re-export it cleanly through `tests/test_support/dorm.py`.
  - `dorm_seeded` (worker-scoped read-only `DormSeededEnv`, seeded once per worker) for read/analytics/graph/plan tests.
  - `dorm_db` (worker-scoped writable `TestDB` with 1-RTT zero-raw-SQL pipelined `DELETE` reset preserving `TypeTable`s) for mutating Dormitory tests.
  - `pg_db` (per-test `t_<hex>` schema) for DDL, migrations, partitioning, RLS, and custom micro-schemas.
- **Dedicated planner `.ambr` snapshots & retired per-folder bloat**:
  - Keep behavioral tests free of `EXPLAIN` noise; pin canonical PostgreSQL 18 planner proofs (`disable_seqscan=True`) in `tests/integration/plans/test_plans.py` + `.ambr` snapshots (`assert plan == pg_snapshot`).
  - Keep RTT budgets (`assert tr.rtts == 1`) explicit in code.
  - Do not create per-folder `tests/**/README.md` or `tests/**/schema.svg` files; *The Elephant Dormitory* book covers tutorials, and only `tests/README.md` is maintained as the test-suite map (`--update-readmes` / `--check-readmes`). The package architecture map lives on `docs/backstage/architecture.md` (see *Architecture maps* below).
- **Capability markers & parallel container isolation**:
  - Use `@pytest.mark.pg("==18")` / `@pytest.mark.pg(">=19")` and `@pytest.mark.pool_mode("direct" | "transaction")` instead of ad-hoc skips.
  - Default local runs target **Python 3.15 × PostgreSQL 18** (`--pg=18`). Pass `--pg=18,19` for PG 19 and `--pgbouncer` for PgBouncer transaction pooling. Never mutate global cluster state inside individual tests.
- **Decoupled coverage gates & Rust `cargo-llvm-cov` ratchet**:
  - Pure unit gate: `pytest -m unit --cov --cov-config=.coveragerc.unit --cov-branch --cov-fail-under=100`
  - Core gate: `pytest -n 4 -m "not docs" --check-readmes --cov=pgdorm --cov-branch --cov-fail-under=100`
  - Rust crates (`pgdorm-ir`, `pgdorm-compiler` golden SQL tests, `pgdorm-wire` TCP fault-injector): `cargo llvm-cov --workspace --exclude pgdorm-py --fail-under-lines 55`.

## Documentation & The Elephant Dormitory (`docs/`, `tools/docsgen/`, `examples/`)
- **Root `README.md` is strictly human-written**: `README.md` is the **only** human-authored document in this repository. Agents and `tools/docsgen` must **never** overwrite, expand, or auto-sync `README.md` unless explicitly instructed by the user.
- **Single source of truth (`tools/docsgen/story.py`)**: One chapter/page registry drives `mkdocs.yml` nav, prev/next links, `examples/README.md`, Story Map tables, and the landing page.
- **GitLab-native & MkDocs-upgraded Markdown**: Never use legacy `{{code:...}}` directives. Embed runnable code, schema models, ERDs, hero metadata, wire SQL transcripts, and nav via invisible `<!-- dorm:... -->` / `<!-- /dorm:... -->` regions synced straight into `.md` files (`uv run --no-sync python tools/docsgen sync`). Comics use `<!-- dorm:comic scene=<name> -->` + blockquotes; callouts use GitHub/GitLab alert syntax (`> [!TIP]`, `> [!WARNING]`) with cast emojis.
- **Live PostgreSQL 18 verification**: `tests/docs/test_examples.py` executes every `examples/<NNN>_<slug>.py` script against PG 18, diffs `# =>` comments against stdout, and snapshots every wire SQL flush into `examples/__wire__/<slug>.sql` (`--update-examples` to refresh).
- **Keeping docs in sync**:
  - `uv run --no-sync python examples/_tools.py sync-names` updates `<NNN>_` LOC prefixes and runs `docsgen sync`.
  - `uv run --no-sync python examples/_tools.py gen-erds` regenerates pure-Rust SVGs in `docs/assets/erd/`.
  - `uv run --no-sync python tools/docsgen check` and `uv run --no-sync --group docs mkdocs build --strict` must pass with zero warnings.

## Architecture Maps & Code Health (`tools/archmap/`, `docs/backstage/architecture.md`)
- **Generated from the live code with standard tools**: grimp (Python import graph, incl. PEP 810 `lazy` imports), cargo-modules (rust-analyzer `use` graph per crate), `cargo metadata` (crate graph), Graphviz `tred` + `dot` (transitive reduction + layered layout), and complexipy (cognitive complexity). SVGs land in `docs/assets/art/diagrams/arch-*.svg`, theme-aware through `--dorm-d-*` variables.
- **Zero drift without Graphviz in CI**: each SVG embeds a sha256 of its DOT source; `tools/archmap/snapshot.json` feeds the `<!-- dorm:arch ... -->` tables so `docsgen check` needs neither grimp nor cargo. `tests/architecture/test_archmap.py` fails on a stale snapshot, a stale Python/crate diagram, a broken import contract, or a budget overrun.
- **Commands**: `uv run --no-sync python tools/archmap update` (needs `brew install graphviz` and `cargo install cargo-modules`; re-renders stale maps, refreshes the snapshot + page, tightens `budget.toml`), `... tools/archmap check --rust` (pre-push), `... tools/archmap hotspots` (commits × cognitive complexity, following renames), `uv run --no-sync lint-imports`, and `uv run --no-sync --with uvicorn import-linter explore pgdorm` (interactive graph UI).

## Benchmarks (`bench/`, `docs/benchmarks/index.md`)
- **Opinionated 7-ORM × 7-workload suite (`bench/run.py`)**: Compares `pgdorm` against SQLAlchemy 2, SQLModel, Django ORM, Tortoise ORM, Piccolo ORM, and Peewee on PostgreSQL 18 using isolated per-ORM subprocesses, hardware CPU instruction/cycle counters (`proc_pid_rusage`), separate `tracemalloc` passes, and a PG v3 wire-observing RTT/SQL-shape proxy. Third-party ORMs live strictly in `[dependency-groups] bench` (never `dependencies` or `dev`).
- **Deterministic regression gate (`bench/check.py`)**: Runs `pgdorm` alone (`dev` deps only, ~5s) in the `pre-push` hook stage to enforce zero-flakiness RTT budgets, O(1) SQL shapes (`UNNEST` / `= ANY($1)`), `__slots__` retained heap (`<= 450 B/row`), zero-hydration `pool.json()` peak heap, and zero-copy Arrow Python heap (`<= 64 KiB`).
- **Zero-drift benchmark docs**: `bench/results.json` drives both `bench/README.md` and top-level `docs/benchmarks/index.md` + 7 theme-aware SVG charts (`docs/assets/art/diagrams/bench-*.svg`) via `<!-- dorm:bench ... -->` regions and `tools/docsgen check`.

## Toolchain, Hooks & Multi-Workspace VCS (`jj`)
- **Stacked Conventional Commits** in `jj`; keep `main` bookmark aligned with the latest clean commit.
- Local Rust toolchain is installed via Homebrew at `/opt/homebrew/opt/rustup/bin` (ensure it precedes `~/.cargo/bin` in `PATH`).
- Always use `uv run --no-sync ...` after `maturin develop` (plain `uv run` can re-sync and strip the editable Rust extension).
- **2-tier hook architecture (`.pre-commit-config.yaml`)**:
  - **Fast inner-loop (`pre-commit` stage, ~5s, 0 Docker)** — run before every commit:
    ```bash
    jj status && uv run --no-sync pre-commit run --all-files
    ```
    Runs `ruff check`, `ruff format --check`, `ty --error unused-ignore-comment`, `mypy --strict`, `examples/_tools.py check` (`docsgen check`), `mkdocs build --strict`, `cargo fmt`, `cargo clippy -D warnings`, `cargo test` (including `protocol_faults.rs`), and `pytest-unit` (unit + architecture + typing + `--check-readmes`, 100% pure-layer branch coverage).
  - **Full verification battery (`pre-push` stage)** — **mandatory** before advancing `main` or pushing:
    ```bash
    jj status && uv run --no-sync pre-commit run --hook-stage pre-push --all-files
    ```
    Runs every fast gate **plus** `maturin develop`, `pytest-core` (live PG 18 integration + 100% branch coverage), `pytest-docs` (live Elephant Dormitory examples + `# =>` stdout + `examples/__wire__/` snapshots + `docsgen`), `archmap-fresh` (`tools/archmap check --rust`), `bench-regression` (`python -m bench.check`), `docs-fresh-db` (all 20 examples on a plain `postgres:18-alpine` set up strictly per `docs/guide/first-shift.md`), and `docs-a11y` (local Chrome + axe-core + responsive layout audit across all built pages).
- **Mandatory Post-Rebase Verification Rule (parallel `jj` workspaces)**:
  - `jj` does **not** automatically execute `.git/hooks/pre-commit` or `.git/hooks/pre-push`.
  - Rebasing parallel workspaces onto `main` frequently merges with **zero textual conflicts** while introducing **semantic regressions** across untouched files (e.g., wire handshake changes breaking `protocol_faults.rs`, or renamed directories breaking `.gitlab-ci.yml`).
  - **Rule:** Never advance `main` (`jj bookmark set main`) or push after a `jj rebase` without first running the full `pre-push` battery (`jj status && uv run --no-sync pre-commit run --hook-stage pre-push --all-files`) **on the rebased commit** and confirming every hook passes.

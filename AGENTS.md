# AGENTS.md — `pgdorm` Engineering Principles & Conventions

## Core Architecture
- **100% PostgreSQL 18+**: Baseline is `server_version_num >= 180_000`; PG 19+ features (`>= 190_000`) are additive and capability-gated before hitting the wire.
- **Rust core, thin Python surface**: Schema IR (`pgdorm-ir`), SQL compiler (`pgdorm-compiler`), and Tokio PG v3 binary wire client (`pgdorm-wire`) live in Rust; `pgdorm-py` exposes PyO3 `abi3-py3.14` bindings to Python 3.14+.
- **Vertical slices only**: Never land unused Rust code without an immediate Python API and live PostgreSQL integration test exercising it.
- **1-RTT & O(1) `pg_stat_statements` invariants**:
  - Always emit `= ANY($1)` (never variable-length `IN ($1, ..., $N)`).
  - Always bulk-insert via `UNNEST(...) WITH ORDINALITY ORDER BY u.ord`.
  - Fuse lazy `BEGIN`, transaction-scoped `set_config(..., true)` (RLS), `pg_temp` staging (`ON COMMIT DELETE ROWS` with per-connection init tracking on direct pools, `ON COMMIT DROP` on transaction poolers), and `COMMIT` into single-`Sync` pipelines.
  - **PgBouncer / transaction-pooling hygiene**: `Pool.connect(..., pool_mode="transaction")` omits startup `options` (`08P01`), fails loudly if a staging table uses `on_commit="delete_rows"`, and supports `prepared_statements=False` (unnamed `""` statements) for `max_prepared_statements = 0` proxies.
  - Send `Execute { max_rows: 0 }` (preserves PG parallel query workers) and eager `Close(Portal)` before `Sync`.
- **Schema & Join Defaults**:
  - Default table names are derived from the class name in singular `snake_case` (`OrderItem` → `"order_item"`; explicit `name="..."` override allowed). Every permanent table — including child and junction/link tables — must declare its own `<table_name>_id` primary key (`SchemaLintError`, with PG-mandated exemptions for `temp=True`, `TemporalPrimaryKey`, `partition_by` requiring `<table_name>_id` + partition cols, CTI shared-PK subtypes, and opt-out `strict_pk=False`); use `pg.Unique(...)` for composite uniqueness.
  - Regular entity `Col[int]` PKs default to `BIGINT` (`int8`), while `pg.TypeTable` / `IntEnum` lookup PKs default to `INTEGER` (`int4`, overridable via `pg.Int2`, `pg.BigInt`, or `UUID`) with an enforced unique `code` column and flexible seeding (`code_fn=` / `codes=`). String discriminators are forbidden: `pg.discriminator(TypeTable.pk)` must always reference a `TypeTable` PK and variants must be members of its enum.
  - `auto_index_fk = True` by default with leftmost-prefix deduplication against PK, column/table `UNIQUE`, and explicit indexes.
  - Auto-emit `JOIN ... USING (...)` whenever FK and referenced columns share symmetric names; fall back to `ON` for role-named FKs; fail loudly via `JoinLintError` on ambiguous FKs, violated `require_using=True`, or unindexed FKs without `.allow_seq_scan(reason=...)`.

## Code Style & Module Hygiene
- **Python 3.14 native & zero raw SQL**:
  - Do **not** add `from __future__ import annotations` (PEP 649 is native).
  - **Zero raw SQL execution**: `pgdorm` intentionally forbids public raw SQL execution (`query_raw`, `execute_raw`, `pg.sql`, `pg.raw`, `pg.RunSql` do not exist; AST-enforced in `tests/test_architecture.py`). Express all queries, catalog introspection, scalar expressions (`pg.select_expr`, `pg.func`, `pg.cast`, `pg.lit`), recursive CTEs, and migrations through typed Python ORM primitives.
  - Keep `pg.Table` models slot-backed (`__slots__`, zero `__dict__` bloat) and `ty`-clean with zero `# type: ignore` workarounds in user code.
- **Minimal comments**: Skip boilerplate file-top or class docstrings. Write comments/docstrings only when explaining *why*, a non-obvious invariant, or a PostgreSQL protocol/planner quirk.
- **Focused modules**: Keep source files compact (~150–350 LOC) with clear single responsibilities rather than accumulating monoliths.
- **Layered subpackages (`python/pgdorm/`)**: Organize internals into strictly layered public subpackages (`_pgdorm` ← `model/` ← `query/` ← `runtime/` ← `migrate/` ← `typing` ← `pgdorm` ← `testing`) with `_`-prefixed private implementation files, facade-only cross-package imports (through each subpackage's `__init__.py`), zero `if TYPE_CHECKING:` blocks, and zero `Any` in `_pgdorm.pyi` (all AST-enforced in `tests/test_architecture.py`). Migrations live under `pgdorm.migrate` (not re-exported on root `pgdorm`), and static typing protocols/aliases live under `pgdorm.typing`.
- **Canonical SQL formatting**: Clause-per-line uppercase keywords, 2-space indent for >3-column projections / multi-field `SET` / `MERGE` arms, and optional trailing `\n/* op:<area>.<op> */` comment when `.tag(...)` is set (trailing so PostgreSQL `pg_stat_statements` preserves the operation tag).

## Testing & Executable Specs
- **Tests are examples**: Organize integration tests in unnumbered, single-word (optionally nested) folders (`tests/quickstart/`, `tests/relations/composite/`, `tests/models/mixins/`).
- **Artifacts per spec**: `schema.py`, `test_*.py`, `syrupy` `pg_snapshot` (`__snapshots__/`), plus auto-generated, drift-checked `README.md` + pure-Rust `schema.svg` (`--update-readmes` / `--check-readmes`).
- **Explicit invariants**: Never hide RTT counts (`assert tr.rtts == 1`) or planner index checks (`plan.assert_uses_index(...)` with `disable_seqscan=True`) solely inside snapshots.
- **Single-container parallel isolation**:
  - Default local runs target **Python 3.14 × PostgreSQL 18** (`--pg=18`). Pass `--pg=18,19` for PG 19 verification and `--pgbouncer` to run the suite through PgBouncer (`pool_mode=transaction`, SCRAM-SHA-256).
  - Every test gets its own `t_<hex>` schema (so real `COMMIT`, `SAVEPOINT`, and pools work cleanly). Under `pytest -n 4`, workers coordinate via `FileLock` to share **one** PostgreSQL container.
  - Never mutate global cluster state inside individual tests (no `pg_stat_statements_reset()`, no per-test `CREATE ROLE`; put shared roles/extensions in `tests/conftest.py` bootstrap).

## Documentation & The Elephant Dormitory (`docs/`, `tools/docsgen/`, `examples/`)
- **Single source of truth (`tools/docsgen/story.py`)**: One chapter/page registry drives `mkdocs.yml` nav, prev/next links, `examples/README.md`, Story Map tables, and the landing page.
- **GitLab-native & MkDocs-upgraded Markdown**: Never use legacy `{{code:...}}` directives. Embed runnable code, schema models, ERDs, hero metadata, wire SQL transcripts, and nav via invisible `<!-- dorm:... -->` / `<!-- /dorm:... -->` regions synced straight into `.md` files (`uv run --no-sync python tools/docsgen sync`). Comics use `<!-- dorm:comic scene=<name> -->` + blockquotes; callouts use GitHub/GitLab alert syntax (`> [!TIP]`, `> [!WARNING]`) with cast emojis.
- **Live PostgreSQL 18 verification**: `tests/test_examples.py` executes every `examples/<NNN>_<slug>.py` script against PG 18, diffs `# =>` comments against stdout, and snapshots every wire SQL flush into `examples/__wire__/<slug>.sql` (`--update-examples` to refresh).
- **Keeping docs in sync**:
  - `uv run --no-sync python examples/_tools.py sync-names` updates `<NNN>_` LOC prefixes and runs `docsgen sync`.
  - `uv run --no-sync python examples/_tools.py gen-erds` regenerates pure-Rust SVGs in `docs/assets/erd/`.
  - `uv run --no-sync python tools/docsgen check` and `uv run --no-sync --group docs mkdocs build --strict` must pass with zero warnings.

## Toolchain & VCS (`jj`)
- **Stacked Conventional Commits** in `jj`; keep `main` bookmark aligned with the latest clean commit.
- Local Rust toolchain is installed via Homebrew at `/opt/homebrew/opt/rustup/bin` (ensure it precedes `~/.cargo/bin` in `PATH`).
- Always use `uv run --no-sync ...` after `maturin develop` (plain `uv run` can re-sync and strip the editable Rust extension).
- Before every commit, run:
  ```bash
  jj status && uv run --no-sync pre-commit run --all-files
  ```
  All 8 hooks (`ruff check`, `ruff format --check`, `ty`, `cargo fmt`, `cargo clippy -D warnings`, `cargo test`, `maturin develop`, `pytest --check-readmes`) must pass with zero warnings.

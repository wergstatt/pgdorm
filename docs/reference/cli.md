# CLI Reference

Command-line interface for `pgdorm` migrations, drift detection, and live PostgreSQL compatibility checks (`python -m pgdorm` or `pgdorm`).

The CLI is powered by `cyclopts` under the optional **`pgdorm[cli]`** extra so base `pgdorm` installs stay zero-dependency:

```bash
uv add "pgdorm[cli]"          # or: uvx --from "pgdorm[cli]" pgdorm --help
```

For guided workflows, see **[The Foreman's Toolkit (CLI & CI)](../migrations/07_cli_and_ci_gates.md)**, [First Shift](../guide/first-shift.md), and [Adopting Existing Databases](../assimilation/index.md).

## Command Tree & Shared Options

```text
pgdorm
├── init | doctor | status | drift | plan | sync | baseline | adopt
└── migration   → new | render | upgrade | history | rebase | squash
```

Shared connection and project options are passed **after the leaf subcommand**, and commands only expose the option groups they actually use (`init` and `migration new` take no database flags; `doctor` does not require `--app`):

```bash
pgdorm <subcommand> [subcommand-options] [--app MODULE:ATTR] [--config PATH]
       [--dsn DSN] [--schema SCHEMA ...] [--dir PATH] [--ignore-table TABLE ...]
       [--pool-mode {direct,transaction}] [--prepared-statements | --no-prepared-statements]
       [--json]
```

| Flag | Type / Values | Default | Description |
| :--- | :--- | :--- | :--- |
| `-V`, `--version` | flag | — | Print the installed `pgdorm` version and exit. |
| `--app` | `module.path:attr` | `[tool.pgdorm].app` | Dotted Python target pointing to a `pgm.MigrationApp` (not required for `init`, `migration new`, or `doctor`). |
| `--config` | `PATH` | `./pyproject.toml` | Path to `pyproject.toml` containing `[tool.pgdorm]`. |
| `--dsn` | `str` | `$DATABASE_URL` or `[tool.pgdorm].dsn` | PostgreSQL connection DSN. |
| `--schema` | `str` (repeatable) | App schema / `public` | Target PostgreSQL schema(s). |
| `--dir` | `PATH` | App `migrations_dir` / `.` | Override migrations directory. (For `pgdorm init`, use `--project-dir`.) |
| `--ignore-table` | `str` (repeatable) | `[]` | Table name to leave untouched during introspection and diffing. Merged with `app.ignore_tables` and `[tool.pgdorm].ignore_tables`. |
| `--pool-mode` | `direct` \| `transaction` | `direct` | Connection pool mode. Use `transaction` behind PgBouncer transaction pooling. |
| `--prepared-statements` / `--no-prepared-statements` | flag | `--prepared-statements` | Toggle unnamed statements (use `--no-prepared-statements` for proxies with `max_prepared_statements = 0`, such as `doctor` and `drift`). |
| `--json` | flag | `false` | Emit machine-readable JSON output. |

### Environment Variables & `pyproject.toml`

- **`DATABASE_URL`**: Default PostgreSQL DSN when `--dsn` is omitted. Takes precedence over `[tool.pgdorm].dsn`.
- **`[tool.pgdorm]`** in `pyproject.toml`:

```toml
[tool.pgdorm]
app = "myapp.db:APP"
dsn = "postgresql://postgres@localhost:5432/myapp"
ignore_tables = ["legacy_audit"]
```

### Exit Codes

| Code | Meaning |
| :---: | :--- |
| `0` | Success (or clean check with no drift). |
| `1` | Configuration error, missing `[cli]` extra, missing DSN/app, failed `doctor` probe, or `MigrationError`. |
| `2` | `drift` detected live `pg_catalog` divergence from `_pgdorm`, or `plan --check` found pending changes (or invalid CLI usage). |
| `3` | `drift` found no recorded `_pgdorm` baseline (use `pgdorm baseline` or `pgdorm plan` to compare against models). |

---

## Core Commands

### `init`

<!-- dorm:cli-usage init -->
Used in: [Quickstart](../guide/first-shift.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md)
<!-- /dorm:cli-usage -->

Scaffold a starter `pgdorm` project layout (`pyproject.toml`, `<pkg>/models.py`, `<pkg>/db.py`, `<pkg>/migrations/__init__.py`, `tests/test_migrations.py`) with no DB connection required.

- `--package` (default `"dorm"`): Python package name to scaffold.
- `--project-dir` (`PATH`, default `.`): Target directory to initialize.

### `doctor`

<!-- dorm:cli-usage doctor -->
Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [Cloud & Managed Postgres](../guide/cloud-postgres.md) · [Quickstart](../guide/first-shift.md) · [The Renovations Overview](../migrations/index.md)
<!-- /dorm:cli-usage -->

Probe live PostgreSQL compatibility without requiring `--app`. Checks server version (`>= 180000`), wire protocol capabilities, and optional write-path features.

- `--write-probe`: Also exercise `pg_temp`, `UNNEST`, and `RETURNING OLD/NEW` inside a rolled-back transaction.
- `--no-prepared-statements`: Run probes using unnamed statements (for proxies with `max_prepared_statements = 0`).

### `status`

<!-- dorm:cli-usage status -->
Used in: [Porting Existing Apps](../guide/porting-existing-apps.md)
<!-- /dorm:cli-usage -->

Show the latest applied migration in `_pgdorm`, whether live `pg_catalog` has drifted, and the count of pending schema operations.

### `drift`

<!-- dorm:cli-usage drift -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [Cookbook](../cookbook/index.md) · [Cookbook · Migration Recovery & DualPool](../cookbook/migration-recovery-and-pgbouncer.md) · +5 more
<!-- /dorm:cli-usage -->

Compare live `pg_catalog` against the last recorded `_pgdorm` snapshot. Exits with code `0` when clean, `2` when drift is detected, or `3` when no baseline exists (use `pgdorm plan` to compare against models).

### `plan`

<!-- dorm:cli-usage plan -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Porting Existing Apps](../guide/porting-existing-apps.md) · +2 more
<!-- /dorm:cli-usage -->

Dry-run the schema diff between live `pg_catalog` and the `MigrationApp` target tables, printing the compiled PostgreSQL DDL steps, lock levels, and potential rename hints.

- `--title` (default `"plan"`): Human-readable title for the planned migration.
- `--check`: Exit with code `2` when pending operations exist (CI gate for missing migrations).
- `--sql`: Emit pure reviewable PostgreSQL DDL statements directly to stdout instead of the summary table.

### `sync`

<!-- dorm:cli-usage sync -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [The Renovations Overview](../migrations/index.md)
<!-- /dorm:cli-usage -->

Zero-file declarative sync: compute the diff, execute online DDL with lock-timeout guards, and record the new UTC-indexed snapshot directly in `_pgdorm`.

- `--title` (required): Human title recorded in `_pgdorm`.
- `--allow-destructive`: Permit destructive operations (`DROP TABLE`, `DROP COLUMN`, etc.).
- `--allow-breaking`: Permit breaking operations (type narrowing, unsafe rewrites).
- `--allow-drift`: Proceed even if live `pg_catalog` drifted from the last recorded snapshot.

### `baseline`

<!-- dorm:cli-usage baseline -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md) · [Migrations Quickstart](../guide/migrations-quickstart.md)
<!-- /dorm:cli-usage -->

Adopt an existing live schema into the `_pgdorm` ledger without executing DDL, recording the current catalog snapshot with an automatic UTC version (or matching an existing revision via `--as-of`).

- `--title` (default `"baseline"`): Baseline migration title.
- `--as-of` (default `None`): Optional existing `Migration.version` in `app.migrations` to mark as the baseline point.

### `adopt`

<!-- dorm:cli-usage adopt -->
Used in: [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [Glossary](../guide/glossary.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md)
<!-- /dorm:cli-usage -->

Adopt an existing database managed by an external migration tool into `_pgdorm`, importing its applied revision provenance into `_pgdorm.legacy_migration_record` and recording a baseline snapshot (automatically ignoring the legacy version table). See [Adopting Existing Databases](../assimilation/index.md) and [Coming From Another ORM?](../guide/coming-from-other-orms.md).

- `--from-alembic` (`PATH | flag`, default `None`): Adopt from `alembic_version` (optionally pass the versions directory path to import the full DAG lineage).
- `--from-django`: Adopt from `django_migrations`, importing all applied `(app, name)` rows and per-app heads.
- `--version-table-schema` (default `None`): Schema holding `alembic_version` or `django_migrations` (defaults to the target schema).
- `--render-initial`: Render a canonical initial `Migration` file from the app's models and baseline `--as-of` it.
- `--out-dir` (`PATH`, default `--dir`): Directory to write the rendered initial migration when `--render-initial` is set.
- `--title` (default `None`): Optional custom title for the baseline/initial migration.

---

## `migration` Command Group

### `migration new`

<!-- dorm:cli-usage migration new -->
Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md)
<!-- /dorm:cli-usage -->

Create an empty or data-backfill `pgm.Migration` skeleton (no DB connection required).

- `--title` (required): Human title for the new migration.
- `--out-dir` (`PATH`, default stdout): Write `<version>_<slug>.py` into this directory instead of stdout.

### `migration render`

<!-- dorm:cli-usage migration render -->
Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · +2 more
<!-- /dorm:cli-usage -->

Render a code-defined Python `pgm.Migration` module from the current schema diff with an automatically generated UTC version (`YYYYMMDD_<6-char base-26 ms>`).

- `--title` (required): Human title for the rendered migration (slugified to `<= 40` chars).
- `--out-dir` (`PATH`, default stdout): Write `<version>_<slug>.py` into this directory instead of stdout.
- `--var-name` (default `None`): Optional Python variable name for the rendered `Migration` constant (defaults to `M_<VERSION>_<SLUG>`).
- `--rename` (repeatable, `table.old_col=new_col` or `schema.table.old_col=new_col`): Emit `RenameColumn` instead of drop+add. Multi-schema apps enforce strict qualification when a table name is ambiguous across schemas and reject unmatched or invalid rename overrides.
- `--rename-table` (repeatable, `old_table=new_table` or `schema.old_table=new_table`): Emit `RenameTable` instead of drop+create (strictly validated across multi-schema boundaries).
- `--from-empty`: Render an initial migration directly from an empty schema offline (no database connection required).
- `--offline`: Replay committed migrations offline via `replay_migrations_to_snapshot()` instead of connecting to PostgreSQL (a live database remains preferred whenever PostgreSQL expression canonicalization is needed).

### `migration upgrade`

<!-- dorm:cli-usage migration upgrade -->
Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md) · [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · +2 more
<!-- /dorm:cli-usage -->

Apply code-defined `pgm.Migration` values registered on the `MigrationApp` (or resolved via `app.resolve_migrations()`) in strictly increasing UTC version order, verifying MD5 `UUID` checksums against `_pgdorm`.

- `--to` (default `None`): Stop upgrading after reaching this target migration version.
- `--allow-destructive`: Permit destructive operations in pending migrations.
- `--allow-breaking`: Permit breaking operations in pending migrations.
- `--allow-newer-migrations`: Tolerate strictly newer applied ledger entries during blue/green rolling deploys.
- `--dry-run`: Preview pending migrations, transaction batches, lock modes, hazards, and SQL without executing DDL or mutating `_pgdorm`.
- `--sql`: Emit pure reviewable SQL statements for all pending migrations (requires `--dry-run`).

### `migration history`

<!-- dorm:cli-usage migration history -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:cli-usage -->

Print the migration history stored in the `_pgdorm` ledger table, including UTC version, mode, status, short MD5 `UUID` checksum, title, duration, and any imported `LegacyMigrationRecord` provenance rows.

### `migration rebase`

<!-- dorm:cli-usage migration rebase -->
Used in: [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md)
<!-- /dorm:cli-usage -->

Re-stamp unapplied local migration files with strictly newer monotonic UTC versions after the latest applied ledger revision (or past `--after` offline), rewriting filenames and `M_<VERSION>_<SLUG>` symbols cleanly when parallel branches collide.

- `--after` (default `None`): Rebase offline past this canonical UTC version without connecting to PostgreSQL.
- `--rev` (repeatable): Specific local migration version(s) to rebase (defaults to all unapplied revisions behind the target tip).

### `migration squash`

<!-- dorm:cli-usage migration squash -->
Used in: [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md)
<!-- /dorm:cli-usage -->

Collapse a prefix of local migration files through `--through` into a single consolidated migration file, preserving `before_snapshot_hash` / `after_snapshot_hash` continuity and removing superseded files.

- `--through` (required): Inclusive upper-bound migration version to squash through.
- `--title` (default `None`): Optional title for the squashed migration (defaults to the tip migration's title).
- `--force`: Permit squashing migrations that are already recorded as live-applied `VERSIONED` entries in `_pgdorm`.

---

## `pgdorm-codegraph`

Optional **`pgdorm[codegraph]`** CLI and stdio MCP server (`pgdorm-codegraph` or `python -m pgdorm.codegraph`) for indexing Rust, PyO3 FFI stubs, Python `pg.Table` models, and Markdown documentation into the disposable `cg` schema inside PostgreSQL. See **[Postgres CodeGraph](../guide/codegraph.md)** for architecture, Copy-on-Write overlays, and MCP tool details.

```bash
uv add "pgdorm[codegraph]"
export PGDORM_CODEGRAPH_DSN="postgresql://localhost:5432/pgd"
```

### Environment Variables

- **`PGDORM_CODEGRAPH_DSN`**: Default PostgreSQL connection DSN for `pgdorm-codegraph` when `--dsn` is omitted.
- **`PGDORM_CODEGRAPH_WORKSPACE`**: Optional default workspace overlay name overriding automatic `.jj/repo` and `.git` worktree detection (`main` for base/standalone checkouts, directory name for secondary workspaces/worktrees).

### Subcommands

| Command | Description |
| :--- | :--- |
| `pgdorm-codegraph init [--reset] [--dsn DSN]` | Create the disposable `cg` schema idempotently (`--reset` drops and rebuilds cleanly without touching `_pgdorm`). |
| `pgdorm-codegraph sync [--with-metrics] [--sql-cov PATH] [--workspace NAME] [--root PATH] [--dsn DSN]` | Stat-skipped incremental extraction and sync into `workspace="main"` (default) or a Copy-on-Write delta overlay workspace, with optional VCS churn hotspot and SQL branch coverage telemetry ingestion. |
| `pgdorm-codegraph ingest-telemetry [--sql-cov PATH] [--workspace NAME] [--root PATH] [--dsn DSN]` | Ingest `_pgdorm_pytest` SQL coverage JSON (`SQL_SHAPE` nodes & `EXECUTES_SHAPE` edges) and VCS churn hotspots (`hotspot_score`) without re-syncing files. |
| `pgdorm-codegraph status [--workspace NAME] [--root PATH] [--dsn DSN]` | Print repository, workspace, file, symbol, and edge counts stored in `cg.*`. Fresh secondary workspaces automatically fall back to reading `main` before their first `sync`. |
| `pgdorm-codegraph query <text> [--workspace NAME] [--limit N] [--offset N]` | Hybrid GIN `TsVector` full-text (`ts_rank`) and substring search across Rust, Python, `pg.Table`, `PG_COLUMN`, `SQL_SHAPE`, and Markdown `DOC_SECTION` nodes. |
| `pgdorm-codegraph explore <text> [--workspace NAME] [--limit N]` | Render a token-lean area overview of matching symbols, health badges, compact 35-line snippets, and local neighborhood (source code prioritized over tests and docs). |
| `pgdorm-codegraph node <symbol> [--workspace NAME]` | Show a container's structural outline or a symbol's line-numbered snippet (up to 120 lines) plus complexity/param/hotspot/SQL-shape/escape-hatch badges and grouped direct callers/callees. |
| `pgdorm-codegraph callers <symbol> [--workspace NAME] [--limit N] [--offset N]` | List incoming callers and cross-layer references for `<symbol>`, deduplicated with grouped call-site lines. |
| `pgdorm-codegraph callees <symbol> [--workspace NAME] [--limit N] [--offset N]` | List outgoing calls, table/column reads and writes, and bindings from `<symbol>` with target definition spans separated from caller call-site lines. |
| `pgdorm-codegraph impact <symbol> [--workspace NAME] [--max-depth N]` | Summary-first transitive blast radius with mega-hub dampening and hotspot badges, ordered by Rust crates, FFI hops, unit/integration tests, docs, and Python files. |
| `pgdorm-codegraph affected [<files...>] [--diff] [--rev REV] [--workspace NAME] [--max-depth N]` | Map changed file paths, `file:start-end` span specs (innermost-enclosing scoping), or `--diff` hunks (auto-detecting `.jj` and `.git`) to impacted Rust crates, FFI hops, depth-ranked unit/integration tests, docs, and Python files. |
| `pgdorm-codegraph trace <source> <target> [--direction {both,forward,reverse}] [--max-depth N] [--include-tests] [--workspace NAME]` | Find the shortest cycle-safe cross-layer path between `<source>` and `<target>` across Rust, PyO3 FFI (`FFI_BINDS` bidirectional), Python, and Markdown docs (default `--direction both`, `--max-depth 6`, tests excluded unless `--include-tests`). |
| `pgdorm-codegraph schema [target] [--workspace NAME] [--root PATH] [--dsn DSN]` | Inspect `PG_TABLE` models, `PG_COLUMN` types/flags, `PG_CONSTRAINT` definitions, outgoing/incoming FKs, readers/writers, and escape hatches. |
| `pgdorm-codegraph audit [--workspace NAME] [--root PATH] [--dsn DSN]` | Audit untransacted table writes, Rung-2 escape hatches with reasons, unreferenced `PG_COLUMN`s, uncovered `SQL_SHAPE` branches, and top complexity/churn hotspots. |
| `pgdorm-codegraph viz [--mode {fullstack,schema,impact,trace}] [--target SYM] [--format {dot,svg}] [--max-depth N] [--workspace NAME]` | Render pure-Python Graphviz DOT (or `tred` + `dot -Tsvg` SVG when `--format svg` is requested) for full-stack, schema, impact, or trace views. |
| `pgdorm-codegraph drop-workspace <workspace> [--repo-key KEY] [--dsn DSN]` | Delete a secondary workspace overlay in 1 RTT via `ON DELETE CASCADE` (`main` is protected). |
| `pgdorm-codegraph serve --mcp [--dsn DSN]` | Start the 10-tool stdio JSON-RPC MCP server. |

### MCP Tools

All 10 tools served by `pgdorm-codegraph serve --mcp` accept an optional `workspace` argument (default `"main"`):

| Tool | Required Args | Optional Args | Description |
| :--- | :--- | :--- | :--- |
| `pgdorm_cg_explore` | `query` | `workspace`, `limit` | Ranked area overview with health badges, compact 35-line snippets, and local neighborhood. |
| `pgdorm_cg_node` | `symbol` | `workspace`, `include_code` | Container outline or symbol snippet (up to 120 lines) with health/SQL-shape/escape-hatch badges and grouped direct neighbors. |
| `pgdorm_cg_search` | `query` | `workspace`, `limit`, `offset` | Paginated hybrid GIN `TsVector` + substring symbol search with exact-match and source-priority ranking. |
| `pgdorm_cg_callers` | `symbol` | `workspace`, `limit`, `offset` | Paginated incoming callers and references, deduplicated with grouped call-site lines. |
| `pgdorm_cg_callees` | `symbol` | `workspace`, `limit`, `offset` | Paginated outgoing targets with definition spans separated from caller lines. |
| `pgdorm_cg_impact` | `symbol` | `workspace`, `max_depth` | Summary-first transitive blast radius with mega-hub dampening and hotspot badges. |
| `pgdorm_cg_affected` | `files` | `workspace`, `max_depth` | Maps file paths or `file:start-end` span specs to impacted crates, FFI hops, tests, and docs. |
| `pgdorm_cg_trace` | `source`, `target` | `workspace`, `direction`, `max_depth`, `include_tests` | Shortest cycle-safe cross-layer path across Rust, PyO3 FFI, Python, and Markdown docs. |
| `pgdorm_cg_schema` | — | `target`, `workspace` | Inspect `PG_TABLE` schemas, columns, constraints, FKs, readers, writers, and escape hatches. |
| `pgdorm_cg_audit` | — | `workspace` | Architectural audit of untransacted writes, escape hatches, unreferenced columns, uncovered SQL shapes, and hotspots. |

# CLI Reference

Command-line interface for `pgdorm` migrations, drift detection, and live PostgreSQL compatibility checks (`python -m pgdorm` or `pgdorm`).

The CLI is powered by lazy-loaded `typer` (`typer>=0.29.1`, never imported on library startup) and ships built into `pgdorm` with shell completion (`--install-completion` / `--show-completion`):

```bash
uv add pgdorm                 # or: uvx pgdorm --help
pgdorm --install-completion   # bash, zsh, fish, powershell
```

For guided workflows, see **[The Foreman's Toolkit (CLI & CI)](../migrations/07_cli_and_ci_gates.md)**, [First Shift](../guide/first-shift.md), and [Adopting Existing Databases](../assimilation/index.md).

## Command Tree & Shared Options

```text
pgdorm
├── init | doctor | status | drift | plan | sync | baseline | adopt
├── migration   → new | render | upgrade | history | rebase | squash
└── skills      → install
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
| `--app` | `module.path:attr` | `[tool.pgdorm].app` | Dotted Python target pointing to a `pgdm.MigrationApp` (not required for `init`, `migration new`, or `doctor`). |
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
| `1` | Configuration error, missing DSN/app, failed `doctor` probe, or `MigrationError`. |
| `2` | `drift` detected live `pg_catalog` divergence from `_pgdm`, or `plan --check` found pending changes (or invalid CLI usage). |
| `3` | `drift` found no recorded `_pgdm` baseline (use `pgdorm baseline` or `pgdorm plan` to compare against models). |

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

Show the latest applied migration in `_pgdm`, whether live `pg_catalog` has drifted, and the count of pending schema operations.

### `drift`

<!-- dorm:cli-usage drift -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [Cookbook](../cookbook/index.md) · [Cookbook · Migration Recovery & DualPool](../cookbook/migration-recovery-and-pgbouncer.md) · +4 more
<!-- /dorm:cli-usage -->

Compare live `pg_catalog` against the last recorded `_pgdm` snapshot. Exits with code `0` when clean, `2` when drift is detected, or `3` when no baseline exists (use `pgdorm plan` to compare against models).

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

Zero-file declarative sync: compute the diff, execute online DDL with lock-timeout guards, and record the new UTC-indexed snapshot directly in `_pgdm`.

- `--title` (required): Human title recorded in `_pgdm`.
- `--allow-destructive`: Permit destructive operations (`DROP TABLE`, `DROP COLUMN`, etc.).
- `--allow-breaking`: Permit breaking operations (type narrowing, unsafe rewrites).
- `--allow-drift`: Proceed even if live `pg_catalog` drifted from the last recorded snapshot.

### `baseline`

<!-- dorm:cli-usage baseline -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md) · [Migrations Quickstart](../guide/migrations-quickstart.md)
<!-- /dorm:cli-usage -->

Adopt an existing live schema into the `_pgdm` ledger without executing DDL, recording the current catalog snapshot with an automatic UTC version (or matching an existing revision via `--as-of`).

- `--title` (default `"baseline"`): Baseline migration title.
- `--as-of` (default `None`): Optional existing `Migration.version` in `app.migrations` to mark as the baseline point.

### `adopt`

<!-- dorm:cli-usage adopt -->
Used in: [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [Glossary](../guide/glossary.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md)
<!-- /dorm:cli-usage -->

Adopt an existing database managed by an external migration tool into `_pgdm`, importing its applied revision provenance into `_pgdm.legacy_migration_record` and recording a baseline snapshot (automatically ignoring the legacy version table). See [Adopting Existing Databases](../assimilation/index.md) and [Coming From Another ORM?](../guide/coming-from-other-orms.md).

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

Create an empty or data-backfill `pgdm.Migration` skeleton (no DB connection required).

- `--title` (required): Human title for the new migration.
- `--out-dir` (`PATH`, default stdout): Write `<version>_<slug>.py` into this directory instead of stdout.

### `migration render`

<!-- dorm:cli-usage migration render -->
Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · +2 more
<!-- /dorm:cli-usage -->

Render a code-defined Python `pgdm.Migration` module from the current schema diff with an automatically generated UTC version (`YYYYMMDD_<6-char base-26 ms>`).

- `--title` (required): Human title for the rendered migration (slugified to `<= 40` chars).
- `--out-dir` (`PATH`, default stdout): Write `<version>_<slug>.py` into this directory instead of stdout.
- `--var-name` (default `None`): Optional Python variable name for the rendered `Migration` constant (defaults to `M_<VERSION>_<SLUG>`).
- `--rename` (repeatable, `table.old_col=new_col` or `schema.table.old_col=new_col`): Emit `RenameColumn` instead of drop+add. Multi-schema apps enforce strict qualification when a table name is ambiguous across schemas and reject unmatched or invalid rename overrides.
- `--rename-table` (repeatable, `old_table=new_table` or `schema.old_table=new_table`): Emit `RenameTable` instead of drop+create (strictly validated across multi-schema boundaries).
- `--from-empty`: Render an initial migration directly from an empty schema offline (no database connection required).
- `--offline`: Replay committed migrations offline via `replay_migrations_to_snapshot()` instead of connecting to PostgreSQL (a live database remains preferred whenever PostgreSQL expression canonicalization is needed).
- `--allow-empty`: Emit a valid empty `Migration` module even when the schema diff has zero operations.
- `--no-rename`: Disable interactive/heuristic rename detection and emit plain drop+add operations instead.

### `migration upgrade`

<!-- dorm:cli-usage migration upgrade -->
Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md) · [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · +2 more
<!-- /dorm:cli-usage -->

Apply code-defined `pgdm.Migration` values registered on the `MigrationApp` (or resolved via `app.resolve_migrations()`) in strictly increasing UTC version order, verifying MD5 `UUID` checksums against `_pgdm`.

- `--to` / `--target` (default `None`): Stop upgrading after reaching this target migration version.
- `--allow-destructive`: Permit destructive operations in pending migrations.
- `--allow-breaking`: Permit breaking operations in pending migrations.
- `--allow-newer-migrations`: Tolerate strictly newer applied ledger entries during blue/green rolling deploys.
- `--dry-run`: Preview pending migrations, transaction batches, lock modes, hazards, and SQL without executing DDL or mutating `_pgdm`.
- `--sql`: Emit pure reviewable SQL statements for all pending migrations (requires `--dry-run`).

### `migration history`

<!-- dorm:cli-usage migration history -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:cli-usage -->

Print the migration history stored in the `_pgdm` ledger table, including UTC version, mode, status, short MD5 `UUID` checksum, title, duration, and any imported `LegacyMigrationRecord` provenance rows.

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
- `--force`: Permit squashing migrations that are already recorded as live-applied `VERSIONED` entries in `_pgdm`.

---

## `skills` Command Group

### `skills install`

<!-- dorm:cli-usage skills install -->
Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:cli-usage -->

Install or CI-verify the five bundled, version-pinned `pgdorm-*` Agent Skills (`SKILL.md` files covering models, queries, pipelines, testing, and migrations) without requiring a database connection or modifying user-owned skills outside the `pgdorm-*` prefix.

- `--dir` (`PATH`, repeatable): Override target skills directories (defaults to `.agents/skills` and `.claude/skills`).
- `--check`: Exit with code `2` if any bundled `pgdorm-*` skill is missing or out of date without writing files.
- `--json`: Emit machine-readable JSON output.

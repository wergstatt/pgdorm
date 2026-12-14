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
├── init | doctor | status | drift | plan | sync | baseline
└── migration   → new | render | upgrade | history
```

Shared connection and project options are passed **after the leaf subcommand**, and commands only expose the option groups they actually use (`init` and `migration new` take no database flags; `doctor` does not require `--app`):

```bash
pgdorm <subcommand> [subcommand-options] [--app MODULE:ATTR] [--config PATH]
       [--dsn DSN] [--schema SCHEMA ...] [--dir PATH] [--ignore-table TABLE ...]
       [--pool-mode {direct,transaction}] [--json]
```

| Flag | Type / Values | Default | Description |
| :--- | :--- | :--- | :--- |
| `-V`, `--version` | flag | — | Print the installed `pgdorm` version and exit. |
| `--app` | `module.path:attr` | `[tool.pgdorm].app` | Dotted Python target pointing to a `pgm.MigrationApp` (not required for `init`, `migration new`, or `doctor`). |
| `--config` | `PATH` | `./pyproject.toml` | Path to `pyproject.toml` containing `[tool.pgdorm]`. |
| `--dsn` | `str` | `$DATABASE_URL` or `[tool.pgdorm].dsn` | PostgreSQL connection DSN. |
| `--schema` | `str` (repeatable) | App schema / `public` | Target PostgreSQL schema(s). |
| `--dir` | `PATH` | App `migrations_dir` / `.` | Override migrations directory (or target directory for `pgdorm init`). |
| `--ignore-table` | `str` (repeatable) | `[]` | Table name to leave untouched during introspection and diffing. Merged with `app.ignore_tables` and `[tool.pgdorm].ignore_tables`. |
| `--pool-mode` | `direct` \| `transaction` | `direct` | Connection pool mode. Use `transaction` behind PgBouncer transaction pooling. |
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

---

## Core Commands

### `init`

<!-- dorm:cli-usage init -->
Used in: [Quickstart](../guide/first-shift.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md)
<!-- /dorm:cli-usage -->

Scaffold a starter `pgdorm` project layout (`pyproject.toml`, `<pkg>/models.py`, `<pkg>/db.py`, `<pkg>/migrations/__init__.py`, `tests/test_migrations.py`) with no DB connection required.

- `--package` (default `"dorm"`): Python package name to scaffold.
- `--dir` (`PATH`, default `.`): Target directory to initialize.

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
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md) · [Adopting Existing Databases](../assimilation/index.md) · +3 more
<!-- /dorm:cli-usage -->

Compare live `pg_catalog` against the last recorded `_pgdorm` snapshot. Exits with code `0` when clean or `2` when drift is detected.

### `plan`

<!-- dorm:cli-usage plan -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Porting Existing Apps](../guide/porting-existing-apps.md) · [Welcome](../index.md) · +1 more
<!-- /dorm:cli-usage -->

Dry-run the schema diff between live `pg_catalog` and the `MigrationApp` target tables, printing the compiled PostgreSQL DDL steps, lock levels, and potential rename hints.

- `--title` (default `"plan"`): Human-readable title for the planned migration.
- `--check`: Exit with code `2` when pending operations exist (CI gate for missing migrations).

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
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Migrations Quickstart](../guide/migrations-quickstart.md)
<!-- /dorm:cli-usage -->

Adopt an existing live schema into the `_pgdorm` ledger without executing DDL, recording the current catalog snapshot with an automatic UTC version (or matching an existing revision via `--as-of`).

- `--title` (default `"baseline"`): Baseline migration title.
- `--as-of` (default `None`): Optional existing `Migration.version` in `app.migrations` to mark as the baseline point.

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
Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md) · [The Renovations Overview](../migrations/index.md)
<!-- /dorm:cli-usage -->

Render a code-defined Python `pgm.Migration` module from the current schema diff with an automatically generated UTC version (`YYYYMMDD_<6-char base-26 ms>`).

- `--title` (required): Human title for the rendered migration (slugified to `<= 40` chars).
- `--out-dir` (`PATH`, default stdout): Write `<version>_<slug>.py` into this directory instead of stdout.
- `--var-name` (default `None`): Optional Python variable name for the rendered `Migration` constant (defaults to `M_<VERSION>_<SLUG>`).
- `--rename` (repeatable, `table.old_col=new_col`): Emit `rename_column` instead of drop+add.
- `--rename-table` (repeatable, `old_table=new_table`): Emit `rename_table` instead of drop+create.

### `migration upgrade`

<!-- dorm:cli-usage migration upgrade -->
Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md) · +1 more
<!-- /dorm:cli-usage -->

Apply code-defined `pgm.Migration` values registered on the `MigrationApp` in strictly increasing UTC version order, verifying MD5 `UUID` checksums against `_pgdorm`.

- `--to` (default `None`): Stop upgrading after reaching this target migration version.
- `--allow-destructive`: Permit destructive operations in pending migrations.
- `--allow-breaking`: Permit breaking operations in pending migrations.
- `--allow-newer-migrations`: Tolerate strictly newer applied ledger entries during blue/green rolling deploys.

### `migration history`

<!-- dorm:cli-usage migration history -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:cli-usage -->

Print the migration history stored in the `_pgdorm` ledger table, including UTC version, mode, status, short MD5 `UUID` checksum, title, and duration.

# CLI Reference

Command-line interface for `pgdorm` migrations, drift detection, schema assimilation, and live PostgreSQL compatibility checks (`python -m pgdorm` or `pgdorm`).

The CLI is powered by `cyclopts` under the optional **`pgdorm[cli]`** extra so base `pgdorm` installs stay zero-dependency:

```bash
uv add "pgdorm[cli]"          # or: uvx --from "pgdorm[cli]" pgdorm --help
```

For guided workflows, see **[The Foreman's Toolkit (CLI & CI)](../migrations/07_cli_and_ci_gates.md)**, [First Shift](../guide/first-shift.md), and [Schema Assimilation](../assimilation/index.md).

## Command Tree & Shared Options

```text
pgdorm
├── init | doctor | status | drift | plan | sync | baseline | rollback
├── migration   → new | render | upgrade | history
├── objects     → sync | check
├── adopt       → audit | scaffold | plan | apply
└── sql-cov     (registered via optional `pgdorm[wirecov]` / `pgdorm-wirecov` plugin)
```

Shared connection and project options are passed **after the leaf subcommand**, and commands only expose the option groups they actually use (`init` and `migration new` take no database flags; `doctor`, `adopt audit`, and `adopt scaffold` do not require `--app`):

```bash
pgdorm <subcommand> [subcommand-options] [--app MODULE:ATTR] [--config PATH]
       [--dsn DSN] [--schema SCHEMA ...] [--dir PATH] [--ignore-table TABLE ...]
       [--pool-mode {direct,transaction}] [--json]
```

| Flag | Type / Values | Default | Description |
| :--- | :--- | :--- | :--- |
| `-V`, `--version` | flag | — | Print the installed `pgdorm` version and exit. |
| `--app` | `module.path:attr` | `[tool.pgdorm].app` | Dotted Python target pointing to a `pgm.MigrationApp` (not required for `init`, `migration new`, `doctor`, `adopt audit`, `adopt scaffold`). |
| `--config` | `PATH` | `./pyproject.toml` | Path to `pyproject.toml` containing `[tool.pgdorm]`. |
| `--dsn` | `str` | `$DATABASE_URL` or `[tool.pgdorm].dsn` | PostgreSQL connection DSN. |
| `--schema` | `str` (repeatable) | App schema / `public` | Target PostgreSQL schema(s). Pass multiple times (`--schema public --schema analytics`) for multi-schema `adopt audit` and `adopt scaffold`. |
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
| `0` | Success (or clean check with no drift / migratable schema). |
| `1` | Configuration error, missing `[cli]` extra, missing DSN/app, failed `doctor` probe, or `MigrationError`. |
| `2` | `drift` or `objects check` detected live `pg_catalog` divergence from `_pgdorm` / the object mirror (or invalid CLI usage). |
| `3` | `adopt audit` found blocking issues (`migratable == False`). |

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
Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [Cloud & Managed Postgres](../guide/cloud-postgres.md) · [Quickstart](../guide/first-shift.md) · [Path 1 · Schema Evolution & Migrations](../migrations/index.md) · +2 more
<!-- /dorm:cli-usage -->

Probe live PostgreSQL compatibility without requiring `--app`. Checks server version (`>= 180000`), wire protocol capabilities, and optional write-path features.

- `--write-probe`: Also exercise `pg_temp`, `UNNEST`, and `RETURNING OLD/NEW` inside a rolled-back transaction.
- `--no-prepared-statements`: Run probes using unnamed statements (for proxies with `max_prepared_statements = 0`).

### `status`

<!-- dorm:cli-usage status -->
Used in: [Assimilation](../assimilation/index.md) · [Porting Existing Apps](../guide/porting-existing-apps.md)
<!-- /dorm:cli-usage -->

Show the latest applied migration in `_pgdorm`, whether live `pg_catalog` has drifted, and the count of pending schema operations.

### `drift`

<!-- dorm:cli-usage drift -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md) · [Deal Breakers & Matrix](../assimilation/deal-breakers.md) · +5 more
<!-- /dorm:cli-usage -->

Compare live `pg_catalog` against the last recorded `_pgdorm` snapshot. Exits with code `0` when clean or `2` when drift is detected.

### `plan`

<!-- dorm:cli-usage plan -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md)
<!-- /dorm:cli-usage -->

Dry-run the schema diff between live `pg_catalog` (or in-memory replayed `app.migrations` with `--offline`) and the `MigrationApp` target tables, printing the compiled PostgreSQL DDL steps, lock levels, and potential rename hints.

- `--title` (default `"plan"`): Human-readable title for the planned migration.
- `--offline`: Replay `app.migrations` in memory from empty instead of connecting to PostgreSQL.
- `--check`: Exit with code `2` when pending operations exist (CI gate for missing migrations).

### `sync`

<!-- dorm:cli-usage sync -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · +1 more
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

### `rollback`

<!-- dorm:cli-usage rollback -->
Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:cli-usage -->

Roll back applied migrations automatically (newest to oldest) using persisted `_pgdorm.migration` snapshots, executing transactional rollbacks atomically and verifying live `pg_catalog` canonical hashes afterward.

- `--steps` (default `1` when `--to` is omitted): Number of applied migrations to roll back (mutually exclusive with `--to`).
- `--to` (default `None`): Target applied migration version to roll back down to (stops at that version without rolling it back; mutually exclusive with `--steps`).
- `--dry-run`: Print planned reverse steps, lock modes, and hazards without executing DDL.
- `--allow-destructive`: Permit `DESTRUCTIVE` rollback operations (for example `DROP TABLE` when reversing `CreateTable`).
- `--allow-breaking`: Permit `BREAKING` rollback operations (for example `DisableRls`, `DropPolicy`, `RevokeSchema`, or `RenameColumn`).
- `--no-verify-snapshot`: Skip post-rollback live `pg_catalog` canonical hash verification.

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
Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md) · [Path 1 · Schema Evolution & Migrations](../migrations/index.md)
<!-- /dorm:cli-usage -->

Render a tamper-sealed structural JSON manifest (default) or a code-defined Python `pgm.Migration` value from the current schema diff with an automatically generated UTC version (`YYYYMMDD_<6-char base-26 ms>`).

- `--title` (required): Human title for the rendered migration (slugified to `<= 40` chars).
- `--out-dir` (`PATH`, default stdout): Write `<version>_<slug>.json` (or `.py` when `--format python`) into this directory instead of stdout.
- `--format` (`json` | `python`, default `json`, `pgm.enums.MigrationFormat`): Choose tamper-sealed structural JSON (default) or Python module output.
- `--var-name` (default `None`): Optional Python variable name for the rendered `Migration` constant (implies `--format python`; defaults to `M_<VERSION>_<SLUG>`).
- `--offline`: Replay `app.migrations` in memory from empty instead of connecting to PostgreSQL.
- `--rename` (repeatable, `table.old_col=new_col`): Emit `rename_column` instead of drop+add.
- `--rename-table` (repeatable, `old_table=new_table`): Emit `rename_table` instead of drop+create.

### `migration upgrade`

<!-- dorm:cli-usage migration upgrade -->
Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Deal Breakers & Matrix](../assimilation/deal-breakers.md) · [Migrations Quickstart](../guide/migrations-quickstart.md) · [Migration Cookbook](../migrations/cookbook.md) · +1 more
<!-- /dorm:cli-usage -->

Apply code-defined `pgm.Migration` values registered on the `MigrationApp` in strictly increasing UTC version order, verifying MD5 `UUID` checksums against `_pgdorm`.

- `--allow-destructive`: Permit destructive operations in pending migrations.
- `--allow-breaking`: Permit breaking operations in pending migrations.
- `--allow-newer-migrations`: Tolerate strictly newer applied ledger entries during blue/green rolling deploys.

### `migration history`

<!-- dorm:cli-usage migration history -->
Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:cli-usage -->

Print the migration history stored in the `_pgdorm` ledger table, including UTC version, mode, status, short MD5 `UUID` checksum, title, and duration.

---

## `objects` Command Group

### `objects sync`

<!-- dorm:cli-usage objects sync -->
Used in: [Cookbook](../cookbook/index.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md)
<!-- /dorm:cli-usage -->

Sync live programmable objects (functions, views, materialized views, triggers) into the canonical `<migrations_dir>/objects/<schema>/{functions,views,triggers}/<name>__<sig8>.sql` mirror.

- `--no-prune`: Keep stale `.sql` files in the mirror instead of removing them.

### `objects check`

<!-- dorm:cli-usage objects check -->
Used in: [Cookbook](../cookbook/index.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md)
<!-- /dorm:cli-usage -->

Verify that the on-disk canonical SQL object mirror matches live programmable objects in managed schemas (exits `0` when in sync, `2` on drift).

---

## `adopt` Command Group

### `adopt audit`

<!-- dorm:cli-usage adopt audit -->
Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [House Rules & Error Fixes](../guide/house-rules-and-errors.md) · [Deal Breakers & Matrix](../assimilation/deal-breakers.md) · +4 more
<!-- /dorm:cli-usage -->

Audit a live PostgreSQL schema for assimilation readiness (works without `--app`). Reports unmanaged views, triggers, routines, enum types, and `TypeTable` candidates. Exits `0` if migratable or `3` if blockers exist.

- `--no-definitions`: Omit live SQL definitions for unmanaged views, triggers, and routines from JSON output.

### `adopt scaffold`

<!-- dorm:cli-usage adopt scaffold -->
Used in: [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [House Rules & Error Fixes](../guide/house-rules-and-errors.md) · [Deal Breakers & Matrix](../assimilation/deal-breakers.md) · [Framework Differences](../assimilation/differences.md) · +3 more
<!-- /dorm:cli-usage -->

Introspect a live PostgreSQL schema and generate `pgdorm` `Table` models plus an `AdoptionMap` (works without `--app`).

- `--mode` (`assimilate`, the only mode): Generate idiomatic `pgdorm` models plus rename/modernize mappings in an `AdoptionMap`.
- `--type-table` (repeatable): Mark specific lookup tables to scaffold as `pg.TypeTable` subclasses.
- `--strip-prefix` (repeatable): Strip a legacy table-name prefix before singularizing (e.g. `--strip-prefix auth_`).
- `--assimilate-enums`: Convert PostgreSQL `ENUM` columns into normalized `pg.TypeTable` lookup tables in the scaffolded models.
- `--modernize`: Upgrade legacy UUID primary-key defaults (`gen_random_uuid()` / `uuid_generate_v4()`) to `pg.uuidv7()` in the generated models (renamed `SERIAL` PKs always auto-upgrade to `IDENTITY`).
- `--surrogate-pk` (`bigint` | `uuidv7`, default `bigint`): Surrogate primary key type for tables lacking a compliant `<table_name>_id` key.
- `--out` (`FILE.py`, default stdout): Write generated Python module to a file (or `<dir>/models.py` when given a directory) instead of stdout.

### `adopt plan`

<!-- dorm:cli-usage adopt plan -->
Used in: [Coming From Another ORM?](../guide/coming-from-other-orms.md) · [House Rules & Error Fixes](../guide/house-rules-and-errors.md) · [Deal Breakers & Matrix](../assimilation/deal-breakers.md) · [Framework Differences](../assimilation/differences.md) · +2 more
<!-- /dorm:cli-usage -->

Validate an `AdoptionMap` against live `pg_catalog` and dry-run the phased assimilation plan with downstream object impact warnings.

- `--adoption` (optional, default `<app_module>:ADOPTION_MAP`): Dotted Python target `module.path:attr` pointing to a `pgm.AdoptionMap`.
- `--title` (default `"assimilate"`): Title for the planned adoption migration.
- `--format` (`text` | `json` | `sql`, default `text`): Output format for the plan and impact report.

### `adopt apply`

<!-- dorm:cli-usage adopt apply -->
Used in: [Assimilation](../assimilation/index.md)
<!-- /dorm:cli-usage -->

Plan and execute an `AdoptionMap` against the live database in one command (or preview with `--dry-run`).

- `--adoption` (optional, default `<app_module>:ADOPTION_MAP`): Dotted Python target `module.path:attr` pointing to a `pgm.AdoptionMap`.
- `--title` (default `"assimilate"`): Title for the applied adoption migration.
- `--dry-run`: Print the planned SQL statements without executing them.
- `--allow-destructive`: Permit `DESTRUCTIVE` operations.
- `--allow-breaking`: Permit `BREAKING` operations.
- `--allow-unmapped-drops`: Permit dropping unmapped tables or columns during adoption.

---

## Optional Plugins (`pgdorm.cli` Entry Points)

### `sql-cov` (`pgdorm[wirecov]` / `pgdorm-wirecov`)

Registered automatically when the companion **`pgdorm-wirecov`** package is installed (`uv add "pgdorm[cli,wirecov]"`), and also available directly as `pgdorm-wirecov`.

Run a local PostgreSQL v3 loopback coverage proxy (`SqlCoverageProxy`) to measure structural SQL AST branch coverage for any external PostgreSQL client (DuckDB/DuckLake, `libpq`, Go `pgx`, Rust `sqlx`, Python `psycopg`, `psql`). Pass `-- <COMMAND> [ARGS...]` to wrap a command with `DATABASE_URL`, `PGHOST`, `PGPORT`, and `PGSSLMODE=disable` set, or omit `-- <COMMAND>` to run as a foreground daemon until `SIGINT`/`SIGTERM`.

- `--listen` (`HOST:PORT`, default `127.0.0.1:0`): Loopback bind address (`0` selects an ephemeral port).
- `--report` (repeatable, default `term-missing`): Output targets (`term`, `term-missing`, `json:<path>`, `lcov:<path>`, `cobertura:<path>`, `codequality:<path>`, `probes:<path>`).
- `--fail-under` (`0..100`): Exit `1` if structural SQL branch coverage is below the floor.
- `--fail-on-probe-error`: Exit `1` if any shadow coverage probe errored.
- `--fail-on-unprobeable`: Exit `1` if any observed query was unprobeable.
- `--include-pg-catalog`: Include `pg_catalog` / `information_schema` driver queries in the report.
- `--capture-probe-sql`: Retain compiled probe SQL in JSON output (auto-enabled for `--report probes:<path>`).
- `--base-dir` (`DIR`): Base directory for repo-relative POSIX paths in exported reports.
- `--source-map` (`PATH`): Optional JSON source map attributing external SQL shapes/patterns to source files.
- `--dsn-env` (repeatable, default `DATABASE_URL`): Environment variable name(s) set to the proxy DSN in wrapped child processes.

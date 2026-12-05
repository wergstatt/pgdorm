# CLI Reference

Command-line interface for `pgdorm` migrations, drift detection, schema assimilation, and live PostgreSQL compatibility checks (`python -m pgdorm` or `pgdorm`).

For guided workflows, see **[The Foreman's Toolkit (CLI & CI)](../migrations/07_cli_and_ci_gates.md)**, [First Shift](../guide/first-shift.md), and [Schema Assimilation](../assimilation/index.md).

## Global Options & Configuration

Global options precede the subcommand:

```bash
pgdorm [--app MODULE:ATTR] [--config PATH] [--dsn DSN] [--schema SCHEMA]
       [--ignore-table TABLE ...] [--pool-mode {direct,transaction}] [--json]
       <subcommand> [subcommand-options]
```

| Flag | Type / Values | Default | Description |
| :--- | :--- | :--- | :--- |
| `--app` | `module.path:attr` | `[tool.pgdorm].app` | Dotted Python target pointing to a `pgm.MigrationApp` (not required for `doctor`, `audit-schema`, `scaffold`). |
| `--config` | `PATH` | `./pyproject.toml` | Path to `pyproject.toml` containing `[tool.pgdorm]`. |
| `--dsn` | `str` | `$DATABASE_URL` or `[tool.pgdorm].dsn` | PostgreSQL connection DSN. |
| `--schema` | `str` | App schema / `public` | Override the target PostgreSQL schema. |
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
| `1` | Configuration error, missing DSN/app, failed `doctor` probe, or `MigrationError`. |
| `2` | `drift` detected live `pg_catalog` divergence from the last recorded `_pgdorm` snapshot. |
| `3` | `audit-schema` found blocking issues (`migratable == False`). |

---

## Subcommands

### `doctor`

Probe live PostgreSQL compatibility without requiring `--app`. Checks server version (`>= 180000`), wire protocol capabilities, and optional write-path features.

- `--write-probe`: Also exercise `pg_temp`, `UNNEST`, and `RETURNING OLD/NEW` inside a rolled-back transaction.
- `--no-prepared-statements`: Run probes using unnamed statements (for proxies with `max_prepared_statements = 0`).

### `status`

Show the latest applied migration in `_pgdorm`, whether live `pg_catalog` has drifted, and the count of pending schema operations.

### `plan`

Dry-run the schema diff between live `pg_catalog` (or in-memory replayed `app.migrations` with `--offline`) and the `MigrationApp` target tables, printing the compiled PostgreSQL DDL steps, lock levels, and potential rename hints.

- `--title` (default `"plan"`): Human-readable title for the planned migration.
- `--offline`: Replay `app.migrations` in memory from empty instead of connecting to PostgreSQL.

### `sync`

Zero-file declarative sync: compute the diff, execute online DDL with lock-timeout guards, and record the new UTC-indexed snapshot directly in `_pgdorm`.

- `--title` (required): Human title recorded in `_pgdorm`.
- `--allow-destructive`: Permit destructive operations (`DROP TABLE`, `DROP COLUMN`, etc.).
- `--allow-breaking`: Permit breaking operations (type narrowing, unsafe rewrites).
- `--allow-drift`: Proceed even if live `pg_catalog` drifted from the last recorded snapshot.

### `upgrade`

Apply code-defined `pgm.Migration` values registered on the `MigrationApp` in strictly increasing UTC version order, verifying MD5 `UUID` checksums against `_pgdorm`.

- `--allow-destructive`: Permit destructive operations in pending migrations.
- `--allow-breaking`: Permit breaking operations in pending migrations.
- `--allow-newer-migrations`: Tolerate strictly newer applied ledger entries during blue/green rolling deploys.

### `baseline`

Adopt an existing live schema into the `_pgdorm` ledger without executing DDL, recording the current catalog snapshot with an automatic UTC version (or matching an existing revision via `--as-of`).

- `--title` (default `"baseline"`): Baseline migration title.
- `--as-of` (default `None`): Optional existing `Migration.version` in `app.migrations` to mark as the baseline point.

### `drift`

Compare live `pg_catalog` against the last recorded `_pgdorm` snapshot. Exits with code `0` when clean or `2` when drift is detected.

### `history`

Print the migration history stored in the `_pgdorm` ledger table, including UTC version, mode, status, short MD5 `UUID` checksum, title, and duration.

### `render`

Render a code-defined `pgm.Migration` Python value from the current schema diff with an automatically generated UTC version (`YYYYMMDD_<6-char base-26 ms>`).

- `--title` (required): Human title for the rendered migration (slugified to `<= 40` chars).
- `--out-dir` (`PATH`, default stdout): Write `<version>_<slug>.py` into this directory instead of stdout.
- `--var-name` (default `None`): Optional Python variable name for the rendered `Migration` constant (defaults to `M_<VERSION>_<SLUG>`).
- `--offline`: Replay `app.migrations` in memory from empty instead of connecting to PostgreSQL.
- `--rename` (repeatable, `table.old_col=new_col`): Emit `rename_column` instead of drop+add.
- `--rename-table` (repeatable, `old_table=new_table`): Emit `rename_table` instead of drop+create.

### `new`

Create an empty or data-backfill `pgm.Migration` skeleton (no DB connection required).

- `--title` (required): Human title for the new migration.
- `--out-dir` (`PATH`, default stdout): Write `<version>_<slug>.py` into this directory instead of stdout.

### `init`

Scaffold a starter `pgdorm` project layout (`pyproject.toml`, `<pkg>/models.py`, `<pkg>/db.py`, `<pkg>/migrations/__init__.py`, `tests/test_migrations.py`) with no DB connection required.

- `--package` (default `"dorm"`): Python package name to scaffold.
- `--dir` (`PATH`, default `.`): Target directory to initialize.

### `audit-schema`

Audit a live PostgreSQL schema for assimilation readiness (works without `--app`). Reports unmanaged views, triggers, routines, enum types, and `TypeTable` candidates. Exits `0` if migratable or `3` if blockers exist.

- `--no-definitions`: Omit live SQL definitions for unmanaged views, triggers, and routines from JSON output.

### `scaffold`

Introspect a live PostgreSQL schema and generate `pgdorm` `Table` models plus an `AdoptionMap` (works without `--app`).

- `--mode` (`assimilate`, the only mode): Generate idiomatic `pgdorm` models plus rename/modernize mappings in an `AdoptionMap`.
- `--type-table` (repeatable): Mark specific lookup tables to scaffold as `pg.TypeTable` subclasses.
- `--assimilate-enums`: Convert PostgreSQL `ENUM` columns into normalized `pg.TypeTable` lookup tables in the scaffolded models.
- `--modernize`: Upgrade legacy UUID primary-key defaults (`gen_random_uuid()` / `uuid_generate_v4()`) to `pg.uuidv7()` in the generated models (renamed `SERIAL` PKs always auto-upgrade to `IDENTITY`).
- `--surrogate-pk` (`bigint` | `uuidv7`, default `bigint`): Surrogate primary key type for tables lacking a compliant `<table_name>_id` key.
- `--out` (`PATH`, default stdout): Write generated Python module to a file instead of stdout.

### `adopt-plan`

Validate an `AdoptionMap` against live `pg_catalog` and dry-run the phased assimilation plan with downstream object impact warnings.

- `--adoption` (required): Dotted Python target `module.path:attr` pointing to a `pgm.AdoptionMap`.
- `--title` (default `"assimilate"`): Title for the planned adoption migration.
- `--format` (`text` | `json` | `sql`, default `text`): Output format for the plan and impact report.

### `objects-sync`

Sync live programmable objects (functions, views, materialized views, triggers) into the canonical `<migrations_dir>/objects/<schema>/{functions,views,triggers}/<name>__<sig8>.sql` mirror.

- `--no-prune`: Keep stale `.sql` files in the mirror instead of removing them.

### `objects-check`

Verify that the on-disk canonical SQL object mirror matches live programmable objects in managed schemas (exits `0` when in sync, `2` on drift).

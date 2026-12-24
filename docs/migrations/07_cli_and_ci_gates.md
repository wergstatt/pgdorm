# Chapter 7 — The Foreman's Toolkit (CLI & CI)

<!-- dorm:hero -->
**Renovations · Act III · Chapter 7** · 🕛 Year 2 · Autumn · 15:00 · ⏱ 7 min read · 🥜🥜◌◌◌

`pgdorm doctor` · `plan / render / sync` · `pgdorm drift (exit 2)` · `--json & --pool-mode` · `ReadPool static guard`

▶ Run it yourself: [`examples/mig_cli_and_ci_gates.py`](../../examples/mig_cli_and_ci_gates.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lab -->
> *Year 2 · Autumn, 15:00. Otis's test lab is humming with fresh tanks. Maya wants every deploy pipeline — and every AI coding agent — to drive migrations from a single deterministic CLI.*
>
> **🦛 Otis (happy):** Give me a `[tool.pgdorm]` section in `pyproject.toml`, and CI will run `doctor`, `plan --json`, `migration upgrade`, and a `drift` alarm automatically on every commit!
>
> **👩‍💻 Maya (happy):** Wait — what exit code does `pgdorm drift` return when someone edits production behind our back?
>
> **🦛 Otis (smug):** Exit code `2` — distinct from `0` (clean) and `1` (error), and every single subcommand speaks `--json`!

## The mission

Interactive Python helpers are great inside scripts and tests, while production CI/CD pipelines and AI coding agents want a scriptable command-line interface with deterministic exit codes and `--json` output (installed via the optional `pgdorm[cli]` extra). In this renovation, Maya wires up the full `pgdorm` CLI lifecycle:

1. configure `[tool.pgdorm]` in `pyproject.toml` once (`app`, `dsn`, `ignore_tables`),
2. run `pgdorm doctor --write-probe --json` to verify PostgreSQL wire & write capabilities before deploying,
3. preview diffs (`plan --json`), generate checksummed Python migrations (`migration render`), apply (`sync` / `migration upgrade`), and inspect `_pgdorm` (`status`, `migration history`),
4. enforce CI drift gates with `pgdorm drift` (exit `0` clean, exit `2` drifted, exit `0` when isolated with `--ignore-table`),
5. lock out accidental `ReadPool` migrations at type-check time.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Parse human-formatted CLI output with brittle regexes in bash scripts, ignore exit codes, and discover three weeks after deploy that someone ran a manual `CREATE TABLE` in production.

## 1. Zero-boilerplate configuration (`pyproject.toml` + `MigrationApp`)

Export one `MigrationApp` constant from your database module:

<!-- dorm:schema ACT1_TABLES -->
```python title="examples/schema/ · ACT1_TABLES"
ACT1_TABLES: tuple[pgd.AnyTable, ...] = (
    SpeciesType,
    RoomCategoryType,
    LoyaltyTierType,
    Region,
    Dormitory,
    Room,
    Guest,
)
```
<!-- /dorm:schema -->

<!-- dorm:code mig_cli_and_ci_gates#build_app -->
```python title="examples/mig_cli_and_ci_gates.py · build_app"
def build_app() -> pgdm.MigrationApp:
    # Bind the single-source pgd.Registry migration app used by CLI subcommands and CI drift gates.
    return pgdm.MigrationApp(pgd.Registry(*ACT1_TABLES))
```
<!-- /dorm:code -->

Then point `[tool.pgdorm]` in `pyproject.toml` at it so every CLI subcommand inherits your app, DSN fallback, and ignored tables automatically:

```toml
[tool.pgdorm]
app = "myapp.db:APP"
ignore_tables = ["unmanaged_note"]
```

## 2. Live CLI lifecycle (`doctor` → `plan` → `migration render` → `sync` → `drift`)

Every `pgdorm` CLI command is also callable in-process via `await pgdm.run_cli(argv)` (powering `python -m pgdorm` and the `pgdorm` console entry point when `pgdorm[cli]` is installed). All options — including shared connection and project flags (`--dsn`, `--schema`, `--app`, `--config`, `--ignore-table`, `--pool-mode`, `--json`) — follow the leaf subcommand:

<!-- dorm:code mig_cli_and_ci_gates#run_cli_lifecycle -->
```python title="examples/mig_cli_and_ci_gates.py · run_cli_lifecycle" hl_lines="9 25 40 48"
async def run_cli_lifecycle(pool: pgd.Pool) -> None:
    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)
    common = ("--dsn", dsn, "--app", f"{__name__}:APP")

    # 1. Preflight PostgreSQL capability probe (works without --app!).
    rc_doc, out_doc = await _cli("doctor", "--write-probe", "--dsn", dsn, "--json")
    doc = json.loads(out_doc)
    print(f"doctor rc={rc_doc} ok={doc['ok']} major>={doc['server_version_num'] // 10000}")
    # => doctor rc=0 ok=True major>=19

    # 2. Dry-run JSON plan + render a reviewable Python Migration file.
    rc_plan, out_plan = await _cli("plan", "--title", "init_act1", *common, "--json")
    plan_json = json.loads(out_plan)
    rc_ren, out_ren = await _cli(
        "migration",
        "render",
        "--title",
        "init_act1",
        "--var-name",
        "M_INIT_ACT1",
        *common,
    )
    ren_head = next(ln for ln in out_ren.splitlines() if ln.startswith("M_INIT_ACT1"))
    print(f"plan rc={rc_plan} steps={len(plan_json['steps'])} | py_rc={rc_ren} ({ren_head})")
    # => plan rc=0 steps=24 | py_rc=0 (M_INIT_ACT1 = pgdm.Migration()

    # 3. Sync via CLI, then inspect status + history in --json mode.
    rc_sync, out_sync = await _cli("sync", "--title", "init_act1", *common, "--json")
    sync_json = json.loads(out_sync)
    rc_stat, out_stat = await _cli("status", *common, "--json")
    stat_json = json.loads(out_stat)
    rc_hist, out_hist = await _cli("migration", "history", *common, "--json")
    hist_json = json.loads(out_hist)
    assert rc_stat == 0 and rc_hist == 0
    print(
        f"sync rc={rc_sync} status={sync_json['status']} | "
        f"in_sync={stat_json['in_sync']} pending={stat_json['pending_ops']} | "
        f"history={len(hist_json)}"
    )
    # => sync rc=0 status=APPLIED | in_sync=True pending=0 | history=1

    # 4. CI drift gate: exit 0 when clean, exit 2 the instant out-of-band DDL appears!
    rc_clean, _ = await _cli("drift", *common)
    await pool.create_all(UnmanagedNote)
    rc_drifted, _ = await _cli("drift", *common)
    rc_ignored, _ = await _cli("drift", *common, "--ignore-table", "unmanaged_note")
    print(f"drift exit codes: clean={rc_clean} drifted={rc_drifted} ignored={rc_ignored}")
    # => drift exit codes: clean=0 drifted=2 ignored=0
```
<!-- /dorm:code -->

**Exit code contract for CI & agents**

| Exit code | Meaning |
| :---: | :--- |
| `0` | Clean / succeeded (no drift) |
| `1` | Configuration error, missing `[cli]` extra or DSN/`--app`, failed `doctor` probe, or `MigrationError` |
| `2` | `pgdorm drift` detected live `pg_catalog` divergence from `_pgdorm`, or `plan --check` found pending changes |
| `3` | `pgdorm drift` found no baseline recorded in `_pgdorm` |

## 3. Static safety in CI: `ReadPool` rejected before tests even run

Because migration functions accept `Pool` (never `ReadPool`), a strict type checker catches anyone trying to run DDL against a read-only replica at static analysis time:

<!-- dorm:test-code tests/integration/migrations/test_versioned_and_evolution.py#test_migration_functions_reject_read_pool_statically_in_ty -->
```python title="tests/integration/migrations/test_versioned_and_evolution.py · test_migration_functions_reject_read_pool_statically_in_ty"
def test_migration_functions_reject_read_pool_statically_in_ty(tmp_path: Path) -> None:
    bad = tmp_path / "bad_migrator.py"
    bad.write_text(
        "import pgdorm as pgd\n"
        "from pgdorm import typing as pgt\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.integration.migrations.schema import Account\n"
        "\n"
        "async def bad(ro: pgt.ReadPool) -> None:\n"
        "    await pgdm.sync_schema(ro, (Account,), title='bad')\n"
        "    await pgdm.upgrade_schema(ro, ())\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ty",
            "check",
            "--extra-search-path",
            str(_REPO_ROOT / "python"),
            "--extra-search-path",
            str(_REPO_ROOT),
            str(bad),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "invalid-argument-type" in (proc.stdout + proc.stderr)
```
<!-- /dorm:test-code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_cli_and_ci_gates -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 9 statements in 4 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 5 statements pipelined ──
BEGIN;
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE TABLE IF NOT EXISTS core.unmanaged_note (
  unmanaged_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  body TEXT NOT NULL,

  CONSTRAINT pk__unmanaged_note__nkyqdv PRIMARY KEY (unmanaged_note_id)
);
COMMIT;

-- ── round trip 2 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id ASC;
SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
ORDER BY pg_constraint.conname ASC;

-- ── round trip 3 ──
SELECT legacy_migration_record_id, adopted_migration_record_id, target_schema, source_tool, legacy_id, app_label, title, parent_ids, applied_at, adopted_at
FROM _pgdorm.legacy_migration_record
WHERE target_schema = $1
ORDER BY legacy_migration_record_id ASC;

-- ── round trip 4 ──
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2;
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Probed live PostgreSQL wire & write capabilities with `pgdorm doctor --write-probe --json`
> - [x] Executed `plan`, `migration render`, `sync`, `status`, and `migration history` in machine-readable `--json` mode
> - [x] Enforced CI drift gates (`exit 0` clean, `exit 2` drifted, `--ignore-table` isolation)
> - [x] Verified the type checker rejects `ReadPool` in migration APIs

> [!TIP]
> **🧪 Try it yourself**
>
> Run `uv run --no-sync pgdorm doctor --write-probe --dsn "$DATABASE_URL" --pool-mode transaction --json` against PgBouncer — notice `--pool-mode transaction` skips session startup options cleanly! See the full flag table in the [CLI Reference](../reference/cli.md).

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_cli.py`](../../tests/integration/migrations/test_cli.py) · [`tests/integration/migrations/test_versioned_and_evolution.py`](../../tests/integration/migrations/test_versioned_and_evolution.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"CI is airtight! Now make sure every SQL predicate, `CASE` arm, `LEFT JOIN`, and `MERGE` branch across the Dormitory is proven directly inside PostgreSQL with `pytest --pgdorm-sql-cov`."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 6 · Wings, Policies & Living Lookups](06_advanced_pg_evolution.md) | [SQL Branch Coverage →](../guide/sql-branch-coverage.md) |
<!-- /dorm:nav -->

# Migration Cookbook

Copy-paste recipes for every common PostgreSQL schema change on canonical `Dormitory` tables. Each recipe shows the model change, the CLI command, the generated op, and the production deploy ordering.

---

## 1. Add a nullable column or column with a constant default

PostgreSQL adds nullable columns and columns with non-volatile `DEFAULT` values as metadata-only operations (brief `ACCESS EXCLUSIVE` lock, zero table rewrite).

```bash
pgdorm migration render --title "add_quiet_hours" --out-dir dorm/migrations --dsn "$DATABASE_URL"
pgdorm migration upgrade --dsn "$DATABASE_URL"
```

- **Hazard:** None (`SAFE`).
- **Deploy ordering:** Run `pgdorm migration upgrade` before deploying app code that reads the column.

---

## 2. Add a required (`NOT NULL`) column to a populated table

Adding `NOT NULL` without a `DEFAULT` raises `add_not_null_without_default` (`BREAKING`). Split it into three safe steps:

1. Add the column as nullable (`Col[str | None] = pg.col(default=None)`), render, and `upgrade`.
2. Create a data backfill with `pgdorm migration new --title "backfill_phone_e164" --out-dir dorm/migrations` using `pgm.RunPython`.
3. Change the column to `Col[str]` (non-null) and render — `pgdorm` emits `pgm.SetNotNull(...)` using `CHECK (...) NOT VALID` + `VALIDATE CONSTRAINT` (online `SHARE UPDATE EXCLUSIVE` scan).

---

## 3. Widen a column type or change a default

Widening `varchar(16)` → `text` or changing a column `DEFAULT` is metadata-only in PostgreSQL.

```bash
pgdorm plan --dsn "$DATABASE_URL"
pgdorm migration render --title "widen_dormitory_code" --out-dir dorm/migrations --dsn "$DATABASE_URL"
```

---

## 4. Narrow or rewrite a column type

Narrowing a type triggers a table rewrite under `ACCESS EXCLUSIVE` (`BREAKING`). Either:
- Expand-contract with a new column + `RunPython` backfill + drop old column, or
- During a maintenance window, pass `--allow-breaking` to `pgdorm migration upgrade`.

---

## 5. Drop a column safely (app-first deploy ordering)

1. **Deploy 1 (app):** Remove all reads/writes to the column and deploy.
2. **Deploy 2 (migration):** Delete the field from `models.py`, render, and run:
   ```bash
   pgdorm migration render --title "drop_legacy_column" --out-dir dorm/migrations --dsn "$DATABASE_URL"
   pgdorm migration upgrade --allow-destructive --dsn "$DATABASE_URL"
   ```

---

## 6. Rename a column without data loss

`pgdorm plan` detects potential renames and prints a hint. Pass `--rename` to `migration render` so `pgdorm` emits `pgm.RenameColumn(...)` instead of `DropColumn` + `AddColumn`:

```bash
pgdorm migration render --title "rename_guest_phone" \
  --rename guest.phone=contact_phone \
  --out-dir dorm/migrations --dsn "$DATABASE_URL"
```

---

## 7. Rename a table

Pass `--rename-table old=new` to `pgdorm migration render` to emit `pgm.RenameTable(...)`:

```bash
pgdorm migration render --title "rename_dorm_note" \
  --rename-table front_desk_note=desk_note \
  --out-dir dorm/migrations --dsn "$DATABASE_URL"
```

---

## 8. Drop a table

Remove the table from `TABLES` in `models.py`, verify no app code or foreign keys reference it, render, and apply with `--allow-destructive`:

```bash
pgdorm migration render --title "drop_old_table" --out-dir dorm/migrations --dsn "$DATABASE_URL"
pgdorm migration upgrade --allow-destructive --dsn "$DATABASE_URL"
```

---

## 9. Add an index online

Declare `pg.Index(...)` in `__constraints__()` and render. `pgdorm` automatically emits `CREATE INDEX CONCURRENTLY` outside the transaction block (`LockMode.SHARE_UPDATE_EXCLUSIVE`).

---

## 10. Add a foreign key to a populated table (`NOT VALID` → `VALIDATE`)

Declare `pg.fk(...)` on the model and render. With `online=True` (the default on `MigrationApp`), `pgdorm` emits `ADD CONSTRAINT ... FOREIGN KEY ... NOT VALID` followed by `VALIDATE CONSTRAINT`, avoiding a full-table `ACCESS EXCLUSIVE` scan.

---

## 11. Evolve a `TypeTable` lookup value

Add or rename a member on the backing `IntEnum` (e.g. `RoomCategory.SUITE = 5`) and render. `pgdorm` emits `pgm.SyncTypeTable(...)` — pure DML at `LockMode.NONE` with zero `ALTER TYPE` locks.

---

## 12. Data backfill migration (`RunPython`)

Scaffold an empty migration skeleton without touching `models.py`:

```bash
pgdorm migration new --title "backfill_guest_phones" --out-dir dorm/migrations
```

Uncomment the `pgm.RunPython(name="backfill", fn=backfill)` stub and implement your idempotent batch update.

---

## 13. Test migrations in CI (upgrade from empty + zero drift)

Every `pgdorm init` project includes `tests/test_migrations.py`, and `pgdorm`'s own integration suite verifies the `starter/` project end-to-end:

<!-- dorm:test-code tests/integration/migrations/test_starter_e2e.py#test_starter_project_cli_end_to_end -->
```python title="tests/integration/migrations/test_starter_e2e.py · test_starter_project_cli_end_to_end"
@pytest.mark.integration
async def test_starter_project_cli_end_to_end(
    pg_db: TestDB, pg_info: PgContainerInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy `starter/`, render initial migration against live PG, upgrade, verify 0 drift."""
    work = tmp_path / "starter_copy"
    shutil.copytree(STARTER_DIR, work)
    monkeypatch.syspath_prepend(str(work))
    for mod in list(sys.modules):
        if mod == "dorm" or mod.startswith("dorm."):
            sys.modules.pop(mod, None)

    migs_dir = work / "dorm" / "migrations"
    assert (
        await pgm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "initial_schema",
                "--out-dir",
                str(migs_dir),
                "--app",
                "dorm.db:APP",
                "--dsn",
                pg_db.dsn,
                "--schema",
                pg_db.schema,
            ]
        )
        == 0
    )

    for mod in list(sys.modules):
        if mod == "dorm" or mod.startswith("dorm."):
            sys.modules.pop(mod, None)

    import importlib

    db_mod = importlib.import_module("dorm.db")
    app: pgm.MigrationApp = db_mod.APP
    assert len(app.migrations) == 1
    await pgm.upgrade_schema(pg_db, app.migrations, schema=pg_db.schema, tables=app.tables)
    report = await pgm.check_drift(pg_db, schema=pg_db.schema, tables=app.tables)
    assert report.in_sync

    # Live render with --rename flag (no-op rename when already in sync) exercises live rename path.
    assert (
        await pgm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "live_rename_noop",
                "--rename",
                "guest.phone=contact_phone",
                "--app",
                "dorm.db:APP",
                "--dsn",
                pg_info.dsn,
                "--schema",
                pg_db.schema,
            ]
        )
        == 0
    )
```
<!-- /dorm:test-code -->

---

## 14. Crash recovery & PgBouncer `DualPool` production runbook

For step-by-step operator procedures covering stale `RUNNING` `_pgdorm.migration_record` leases, automatic `INVALID` concurrent-index recovery (`MigrationApp.upgrade()` + `pg_index.indisvalid`), and end-to-end PgBouncer `DualPool` wiring (`dual.direct` + `dual.tx`), see **[Production Runbook: Migration Crash Recovery & PgBouncer `DualPool`](../cookbook/migration-recovery-and-pgbouncer.md)**.

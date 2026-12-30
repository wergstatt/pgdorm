# Migration Cookbook

Copy-paste recipes for every common PostgreSQL schema change on canonical `Dormitory` tables. Each recipe shows the model change, the CLI command, the generated op, and the production deploy ordering.

---

## 1. Add a nullable column or column with a constant default

PostgreSQL adds nullable columns and columns with non-volatile `DEFAULT` values as metadata-only operations (brief `ACCESS EXCLUSIVE` lock, zero table rewrite).

```bash
pgdorm migration render --title "add_quiet_hours" --dir dorm/migrations --dsn "$DATABASE_URL"
pgdorm migration upgrade --dsn "$DATABASE_URL"
```

- **Hazard:** None (`SAFE`).
- **Deploy ordering:** Run `pgdorm migration upgrade` before deploying app code that reads the column.

---

## 2. Add a required (`NOT NULL`) column to a populated table

Adding `NOT NULL` without a `DEFAULT` raises `add_not_null_without_default` (`BREAKING`). Split it into three safe steps:

1. Add the column as nullable (`Col[str | None] = pgd.col(default=None)`), render, and `upgrade`.
2. Create a data backfill with `pgdorm migration new --title "backfill_phone_e164" --dir dorm/migrations` using `pgdm.RunPython`.
3. Change the column to `Col[str]` (non-null) and render — `pgdorm` emits `pgdm.SetNotNull(...)` using `CHECK (...) NOT VALID` + `VALIDATE CONSTRAINT` (online `SHARE UPDATE EXCLUSIVE` scan).

---

## 3. Widen a column type or change a default

Widening `varchar(16)` → `text` or changing a column `DEFAULT` is metadata-only in PostgreSQL.

```bash
pgdorm plan --dsn "$DATABASE_URL"
pgdorm migration render --title "widen_dormitory_code" --dir dorm/migrations --dsn "$DATABASE_URL"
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
   pgdorm migration render --title "drop_legacy_column" --dir dorm/migrations --dsn "$DATABASE_URL"
   pgdorm migration upgrade --allow-destructive --dsn "$DATABASE_URL"
   ```

---

## 6. Rename a column without data loss

`pgdorm plan` detects potential renames and prints a hint. Pass `--rename` to `migration render` so `pgdorm` emits `pgdm.RenameColumn(...)` instead of `DropColumn` + `AddColumn`:

```bash
pgdorm migration render --title "rename_guest_phone" \
  --rename guest.phone=contact_phone \
  --dir dorm/migrations --dsn "$DATABASE_URL"
```

---

## 7. Rename a table

Pass `--rename-table old=new` to `pgdorm migration render` to emit `pgdm.RenameTable(...)`:

```bash
pgdorm migration render --title "rename_dorm_note" \
  --rename-table front_desk_note=desk_note \
  --dir dorm/migrations --dsn "$DATABASE_URL"
```

---

## 8. Drop a table

Remove the table from `TABLES` in `models.py`, verify no app code or foreign keys reference it, render, and apply with `--allow-destructive`:

```bash
pgdorm migration render --title "drop_old_table" --dir dorm/migrations --dsn "$DATABASE_URL"
pgdorm migration upgrade --allow-destructive --dsn "$DATABASE_URL"
```

---

## 9. Add an index online

Declare `pgd.Index(...)` in `__constraints__()` and render. `pgdorm` automatically emits `CREATE INDEX CONCURRENTLY` outside the transaction block (`LockMode.SHARE_UPDATE_EXCLUSIVE`).

---

## 10. Add a foreign key to a populated table (`NOT VALID` → `VALIDATE`)

Declare `pgd.fk(...)` on the model and render. With `online=True` (the default on `MigrationApp`), `pgdorm` emits `ADD CONSTRAINT ... FOREIGN KEY ... NOT VALID` followed by `VALIDATE CONSTRAINT`, avoiding a full-table `ACCESS EXCLUSIVE` scan.

> [!NOTE]
> Cyclic physical foreign keys (`A → B` and `B → A`) are intentionally unsupported so schemas stay acyclic and dependency-ordered. Model mutually referencing entities with a dedicated link/association table or a `pgd.logical_fk(...)` instead.

---

## 11. Evolve a `TypeTable` lookup value

Add a member on the backing `IntEnum` (e.g. `RoomCategory.SUITE = 5`) and render. `pgdorm` emits `pgdm.SyncTypeTable(...)` — pure DML at `LockMode.NONE` with zero `ALTER TYPE` locks. Published `TypeTable` seed codes are immutable by design: `render` rejects renaming or removing existing codes because historical rows and external integrations depend on stable lookup values (add a new member and deprecate the old one instead).

> [!IMPORTANT]
> **Safe rolling-deployment order:** Deploy the application version that declares the new `TypeTable` or PostgreSQL `Enum` member **first**, before enabling code paths that write it. If an older running instance reads a row containing a member it does not yet declare, hydration raises `pgd.errors.UnknownEnumMemberError` naming the table, column, and unrecognized value.

---

## 12. Data backfill migration (`RunPython`)

Scaffold an empty migration skeleton without touching `models.py`:

```bash
pgdorm migration new --title "backfill_guest_phones" --dir dorm/migrations
```

Uncomment the `pgdm.RunPython(name="backfill", fn=backfill)` stub and implement your idempotent batch update.

---

## 13. Test migrations in CI (upgrade from empty + zero drift)

Every `pgdorm init` project includes `tests/test_migrations.py`, and `pgdorm`'s own integration suite verifies the `starter/` project end-to-end:

<!-- dorm:test-code tests/integration/migrations/test_starter_e2e.py#test_starter_project_cli_end_to_end -->
```python title="tests/integration/migrations/test_starter_e2e.py · test_starter_project_cli_end_to_end"
@pytest.mark.integration
async def test_starter_project_cli_end_to_end(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Copy `starter/`, render initial migration against live PG, upgrade, verify 0 drift."""
    assert pg_db.schema is not None
    work = tmp_path / "starter_copy"
    shutil.copytree(STARTER_DIR, work)
    monkeypatch.syspath_prepend(str(work))
    for mod in list(sys.modules):
        if mod == "dorm" or mod.startswith("dorm."):
            sys.modules.pop(mod, None)

    # Render initial migration without --dir; defaults to app.migrations_dir (dorm/migrations)
    migs_dir = work / "dorm" / "migrations"
    capsys.readouterr()
    assert (
        await pgdm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "initial_schema",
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
    assert "Wrote " in capsys.readouterr().out
    assert len(list(migs_dir.glob("*_initial_schema.py"))) == 1

    for mod in list(sys.modules):
        if mod == "dorm" or mod.startswith("dorm."):
            sys.modules.pop(mod, None)

    import importlib

    db_mod = importlib.import_module("dorm.db")
    app: pgdm.MigrationApp = db_mod.APP
    assert len(app.migrations) == 1
    capsys.readouterr()
    assert (
        await pgdm.run_cli(
            [
                "migration",
                "upgrade",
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
    upgrade_out = capsys.readouterr().out
    assert "Applied 1 migration(s)." in upgrade_out
    assert "Hint:" not in upgrade_out
    report = await pgdm.check_drift(pg_db, schema=pg_db.schema, tables=app.tables)
    assert report.in_sync

    # Online render on an already-synced DB skips writing unless --allow-empty is passed.
    capsys.readouterr()
    assert (
        await pgdm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "noop_online",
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
    assert "No schema changes detected" in capsys.readouterr().out
    assert list(migs_dir.glob("*_noop_online.py")) == []

    empty_out_dir = tmp_path / "empty_online_out"
    capsys.readouterr()
    assert (
        await pgdm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "empty_allowed",
                "--allow-empty",
                "--dir",
                str(empty_out_dir),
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
    assert "Wrote " in capsys.readouterr().out
    assert len(list(empty_out_dir.glob("*_empty_allowed.py"))) == 1

    # Live render with an unmatched --rename flag fails fast instead of silently dropping typos.
    with pytest.raises(ValueError, match=r"matched no Drop/Add pair.*guest\.phone=contact_phone"):
        await pgdm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "live_rename_unmatched",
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

    # Live render with --stdout previews the RenameColumn migration without writing to disk.
    await pgdm.apply_ddl(
        pg_db,
        pgdm.RenameColumn(table="region", old_name="name", new_name="legacy_name"),
        schema=pg_db.schema,
    )
    capsys.readouterr()
    assert (
        await pgdm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "live_rename_matched",
                "--rename",
                "region.legacy_name=name",
                "--stdout",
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
    rendered_rename = capsys.readouterr().out
    assert "pgdm.RenameColumn(" in rendered_rename
    assert 'old_name="legacy_name"' in rendered_rename
    assert 'new_name="name"' in rendered_rename
    assert list(migs_dir.glob("*_live_rename_matched.py")) == []
```
<!-- /dorm:test-code -->

---

## 14. Offline initial render & SQL review previews (`--from-empty`, `--sql`, `--dry-run`)

Render an initial migration without connecting to a database, or inspect pure reviewable PostgreSQL DDL before running against staging/production:

```bash
pgdorm migration render --from-empty --title "initial_schema" --dir dorm/migrations
pgdorm plan --sql --dsn "$DATABASE_URL"
pgdorm migration upgrade --dry-run --sql --dsn "$DATABASE_URL"
```

---

## 15. Document tables and columns (`comment=` → `pgdm.SetComment`)

Attach `comment="..."` to `pgd.Table`, `pgd.TypeTable`, or any field specifier (`pgd.col`, `pgd.fk`, `pgd.jsonb`, etc.). `pgdorm` introspects `pg_description`, includes comments in canonical snapshot hashes, and emits metadata-only `pgdm.SetComment` operations (`COMMENT ON TABLE` / `COMMENT ON COLUMN`) automatically. Clearing a comment emits `IS NULL`; empty strings (`""`) are rejected at class definition time.

---

## 16. Rebase colliding branches & squash history (`rebase` / `squash`)

When two feature branches author migrations concurrently, re-stamp your local unapplied files past the applied tip (or offline via `--after <version>`):

```bash
pgdorm migration rebase --dsn "$DATABASE_URL"
pgdorm migration rebase --after 20260701_aaaaaa
```

Collapse a historical prefix of local revisions through a target version into one clean migration file while preserving snapshot hash continuity:

```bash
pgdorm migration squash --through 20260715_cccccc --title "baseline_q3"
```

---

## 17. Take over a database with an existing external migration table (`render --from-empty` + `baseline`)

When transitioning an existing database whose tables already follow `pgdorm` naming rules (for instance alongside an `alembic_version` or `django_migrations` metadata table), render a canonical initial migration and baseline the live database at that revision while ignoring the legacy metadata table:

```bash
pgdorm migration render --from-empty --title "initial" --dir dorm/migrations --dsn "$DATABASE_URL"
pgdorm baseline --as-of <version> --ignore-table alembic_version --dsn "$DATABASE_URL"
```

Add `ignore_tables=frozenset({"alembic_version"})` (or `"django_migrations"`) to `pgdm.MigrationPolicy(...)` or `[tool.pgdorm]` so `plan`, `sync`, and `drift` leave the old table and its historical revision rows untouched.

**When existing constraint or index names differ:** `pgdorm baseline --as-of <version>` verifies the live schema hash strictly and raises `DriftError` if existing tables use different constraint or index names (such as `<table>_pkey`, `<table>_<col>_key`, or custom `ix_*` names) instead of `pgdorm`'s deterministic names (`pk__*`, `uq__*`, `fk__*`, `ix__*`). Run `pgdorm plan --sql --ignore-table alembic_version --dsn "$DATABASE_URL"` first — `pgdorm` matches structurally identical constraints and indexes and emits metadata-only `ALTER TABLE ... RENAME CONSTRAINT` and `ALTER INDEX ... RENAME TO` statements (no index rebuilds or drops). Either apply those renames once before running `baseline --as-of <version>`, or run `pgdorm baseline --title initial --ignore-table alembic_version` without `--as-of`, then `pgdorm migration render --title align_constraint_names --dir dorm/migrations` and `pgdorm migration upgrade`.

See [Coming From Another ORM?](../guide/coming-from-other-orms.md) and [Adopting Existing Databases](../assimilation/index.md) for full adoption walkthroughs.

---

## 18. Crash recovery, partial resume (`STEP_SKIP`) & PgBouncer `DualPool` production runbook

If a multi-batch migration fails after committing earlier steps (for example, a `CREATE INDEX CONCURRENTLY` step, a `RunPython` step, or a structural DDL barrier fails after a prior transactional batch succeeded), simply fix the root cause and re-run `pgdorm migration upgrade`: the runner skips already-succeeded steps automatically, records `MigrationEventType.STEP_SKIP` in `_pgdm.migration_event_record`, and continues from the first incomplete step.

For step-by-step operator procedures covering stale `RUNNING` `_pgdm.migration_record` leases, automatic `INVALID` concurrent-index recovery (`MigrationApp.upgrade()` + `pg_index.indisvalid`), and end-to-end PgBouncer `DualPool` wiring (`dual.direct` + `dual.tx`), see **[Production Runbook: Migration Crash Recovery & PgBouncer `DualPool`](../cookbook/migration-recovery-and-pgbouncer.md)**.

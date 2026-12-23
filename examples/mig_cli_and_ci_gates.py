# Operational pgdorm CLI & CI gates: doctor, plan, render, sync, status, history, drift & --json.

import asyncio
import contextlib
import io
import json
import os
import tempfile
from pathlib import Path

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import ACT1_TABLES, DATABASE_URL

SCHEMA = "ex_mig_cli_and_ci_gates"


class UnmanagedNote(pg.Table, schema="core"):
    unmanaged_note_id: pg.Col[int] = pg.pk()
    body: pg.Col[str] = pg.col()


def build_app() -> pgm.MigrationApp:
    # Bind the single-source pg.Registry migration app used by CLI subcommands and CI drift gates.
    return pgm.MigrationApp(pg.Registry(*ACT1_TABLES))


APP = build_app()


async def _cli(*args: str) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = await pgm.run_cli(list(args))
    return rc, buf.getvalue()


async def run_cli_lifecycle(pool: pg.Pool) -> None:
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
    # => plan rc=0 steps=24 | py_rc=0 (M_INIT_ACT1 = pgm.Migration()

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


async def verify_offline_migration_tools(pool: pg.Pool) -> None:
    # Exercise offline render --from-empty, migration rebase/squash, and legacy adoption guards.
    with tempfile.TemporaryDirectory() as tmp_dir:
        migs_dir = Path(tmp_dir)
        rc_init, _ = await _cli(
            "migration",
            "render",
            "--from-empty",
            "--title",
            "initial_act1",
            "--dir",
            str(migs_dir),
            "--app",
            f"{__name__}:APP",
        )
        rc_new, _ = await _cli(
            "migration",
            "new",
            "--title",
            "followup_note",
            "--dir",
            str(migs_dir),
        )
        assert rc_init == 0 and rc_new == 0
        migs = pgm.discover_migrations(migs_dir)
        assert len(migs) == 2

        rc_reb, _ = await _cli(
            "migration",
            "rebase",
            "--after",
            "20990101_aaaaaa",
            "--dir",
            str(migs_dir),
            "--app",
            f"{__name__}:APP",
        )
        assert rc_reb == 0
        rebased = pgm.discover_migrations(migs_dir)
        assert rebased[0].version > "20990101_aaaaaa"

        rc_sq, _ = await _cli(
            "migration",
            "squash",
            "--through",
            rebased[-1].version,
            "--title",
            "squashed_act1",
            "--dir",
            str(migs_dir),
            "--app",
            f"{__name__}:APP",
        )
        assert rc_sq == 0
        assert len(pgm.discover_migrations(migs_dir)) == 1

        # Install and CI-verify bundled, version-pinned pgdorm-* Agent Skills offline.
        skills_dir = Path(tmp_dir) / "skills"
        with contextlib.redirect_stdout(io.StringIO()):
            rc_sk_inst = await pgm.run_cli(["skills", "install", "--dir", str(skills_dir)])
            rc_sk_chk = await pgm.run_cli(
                ["skills", "install", "--dir", str(skills_dir), "--check"]
            )
        assert rc_sk_inst == 0 and rc_sk_chk == 0

    # Preview pending upgrades read-only via plan_upgrade -> UpgradeDryRunPlan.
    dry_plan: pgm.UpgradeDryRunPlan = await pgm.plan_upgrade(
        pool, rebased, schema=SCHEMA, tables=ACT1_TABLES
    )
    assert isinstance(dry_plan, pgm.UpgradeDryRunPlan)

    # Verify LegacyMigrationRecord ledger table, adopted_history, AdoptOptions & AdoptResult.
    adopted_rows = await pgm.adopted_history(pool, schema=SCHEMA)
    assert all(isinstance(row, pgm.LegacyMigrationRecord) for row in adopted_rows)
    assert adopted_rows == []
    adopt_opts = pgm.AdoptOptions(ignore_tables=frozenset())
    try:
        adopt_res: pgm.AdoptResult = await pgm.adopt_schema(
            pool, ACT1_TABLES, source="alembic", options=adopt_opts
        )
        assert isinstance(adopt_res, pgm.AdoptResult)
    except pgm.MigrationError as exc:
        assert "alembic_version" in str(exc)


async def run(pool: pg.Pool) -> None:
    await run_cli_lifecycle(pool)
    await verify_offline_migration_tools(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

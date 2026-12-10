# Operational pgdorm CLI & CI gates: doctor, plan, render, sync, status, history, drift & --json.

import asyncio
import contextlib
import io
import json
import os

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import ACT1_TABLES, DATABASE_URL

SCHEMA = "ex_mig_cli_and_ci_gates"


class UnmanagedNote(pg.Table, schema="core"):
    unmanaged_note_id: pg.Col[int] = pg.pk(default=pg.identity())
    body: pg.Col[str] = pg.col()


def build_app() -> pgm.MigrationApp:
    # Bind the core/desk/ops migration app used by CLI subcommands and CI drift gates.
    return pgm.MigrationApp(schemas=("core", "desk", "ops"), tables=ACT1_TABLES)


APP = build_app()
ADOPTION = pgm.AdoptionMap()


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

    # 2. Dry-run JSON plan + render both tamper-sealed JSON (default) and Python manifests.
    rc_plan, out_plan = await _cli("plan", "--title", "init_act1", *common, "--json")
    plan_json = json.loads(out_plan)
    rc_ren_json, out_ren_json = await _cli(
        "migration", "render", "--title", "init_act1", "--format", "json", *common
    )
    ren_manifest = json.loads(out_ren_json)
    assert rc_ren_json == 0 and ren_manifest["schema_version"] == pgm.MIGRATION_JSON_SCHEMA_VERSION
    rc_ren, out_ren = await _cli(
        "migration",
        "render",
        "--title",
        "init_act1",
        "--format",
        "python",
        "--var-name",
        "M_INIT_ACT1",
        *common,
    )
    ren_head = next(ln for ln in out_ren.splitlines() if ln.startswith("M_INIT_ACT1"))
    print(
        f"plan rc={rc_plan} steps={len(plan_json['steps'])} | "
        f"render json_ops={len(ren_manifest['ops'])} py_rc={rc_ren} ({ren_head})"
    )
    # => plan rc=0 steps=27 | render json_ops=16 py_rc=0 (M_INIT_ACT1 = pgm.Migration()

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
    # => sync rc=0 status=APPLIED | in_sync=True pending=2 | history=1

    # 4. Dry-run `rollback` previews automatic ledger reversal without mutating live tables.
    rc_rb, out_rb = await _cli("rollback", "--steps", "1", "--dry-run", *common, "--json")
    rb_json = json.loads(out_rb)
    print(f"rollback dry-run rc={rc_rb} targets={len(rb_json)} steps={len(rb_json[0]['steps'])}")
    # => rollback dry-run rc=0 targets=1 steps=9

    # 5. Dry-run `adopt apply` validates an AdoptionMap against live schema state.
    rc_adopt, out_adopt = await _cli(
        "adopt",
        "apply",
        "--adoption",
        f"{__name__}:ADOPTION",
        "--dry-run",
        *common,
        "--json",
    )
    adopt_json = json.loads(out_adopt)
    print(f"adopt apply dry-run rc={rc_adopt} steps={len(adopt_json['steps'])}")
    # => adopt apply dry-run rc=0 steps=9

    # 6. CI drift gate: exit 0 when clean, exit 2 the instant out-of-band DDL appears!
    rc_clean, _ = await _cli("drift", *common)
    await pool.create_all(UnmanagedNote)
    rc_drifted, _ = await _cli("drift", *common)
    rc_ignored, _ = await _cli("drift", *common, "--ignore-table", "unmanaged_note")
    print(f"drift exit codes: clean={rc_clean} drifted={rc_drifted} ignored={rc_ignored}")
    # => drift exit codes: clean=0 drifted=2 ignored=0


async def run(pool: pg.Pool) -> None:
    await run_cli_lifecycle(pool)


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

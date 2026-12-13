# Cookbook: Zero-downtime rolling blue/green deploy with canonical SQL object mirror checks.

import asyncio
import contextlib
import io
import json
import os
import tempfile
from pathlib import Path

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Booking,
    BookingChannelType,
    BookingStatusType,
    DormitoryHeadcount,
    DormitoryRevenue,
    Payment,
    PaymentMethodType,
)

SCHEMA = "ex_cookbook_rolling_blue_green_deploy"

DEPLOY_TABLES: tuple[pg.AnyTable, ...] = (
    *ACT1_TABLES,
    BookingStatusType,
    BookingChannelType,
    PaymentMethodType,
    Booking,
    Payment,
)
DEPLOY_VIEWS: tuple[type[pg.View], ...] = (DormitoryHeadcount, DormitoryRevenue)

APP = pgm.MigrationApp(
    schemas=("core", "desk", "ops"),
    tables=DEPLOY_TABLES,
    views=DEPLOY_VIEWS,
    migrations_dir=Path("migrations"),
)


async def run_blue_green_deploy(pool: pg.Pool) -> None:
    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)

    # 1. Green pod applies baseline (m1) and expand-phase (m2) versioned migrations.
    await pool.create_all(*DEPLOY_TABLES, *DEPLOY_VIEWS)
    desk_snap = await pgm.introspect_schema(pool, "desk")
    m1 = pgm.Migration(version="20260801_000001", title="baseline_dormitory_v1", ops=())
    m2 = pgm.Migration(version="20260802_000002", title="expand_folio_views_v2", ops=())
    applied = await pgm.upgrade_schema(
        pool, [m1, m2], schema=schema_name, policy=pgm.MigrationPolicy(schemas=APP.schemas)
    )
    print(f"green pod applied={[m.title for m in applied]}")
    # => green pod applied=['baseline_dormitory_v1', 'expand_folio_views_v2']

    # 2. Blue pod booting with [m1] fails strictly, then succeeds with allow_newer_migrations=True.
    try:
        await pgm.upgrade_schema(
            pool, [m1], schema=schema_name, policy=pgm.MigrationPolicy(schemas=APP.schemas)
        )
    except pgm.HistoryDivergenceError:
        print("blue pod strict check: blocked by HistoryDivergenceError")
        # => blue pod strict check: blocked by HistoryDivergenceError

    rolled = await pgm.upgrade_schema(
        pool,
        [m1],
        schema=schema_name,
        policy=pgm.MigrationPolicy(schemas=APP.schemas, allow_newer_migrations=True),
    )
    print(f"blue pod allow_newer_migrations=True: applied={len(rolled)} (safe rolling boot)")
    # => blue pod allow_newer_migrations=True: applied=0 (safe rolling boot)

    # 3. Sync & verify the canonical SQL object mirror via both Python API and pgdorm CLI.
    with tempfile.TemporaryDirectory() as tmp:
        mirror_dir = Path(tmp)
        api_sync = pgm.sync_object_mirror(desk_snap, mirror_dir)
        api_chk = pgm.check_object_mirror(desk_snap, mirror_dir)
        print(f"python mirror: written={len(api_sync.written)} in_sync={api_chk.in_sync}")
        # => python mirror: written=7 in_sync=True

        cli_dir = Path(tmp) / "cli_mirror"
        common = (
            "--dsn",
            dsn,
            "--schema",
            schema_name,
            "--dir",
            str(cli_dir),
            "--app",
            f"{__name__}:APP",
            "--json",
        )
        buf_sync = io.StringIO()
        with contextlib.redirect_stdout(buf_sync):
            rc_sync = await pgm.run_cli(["objects", "sync", *common])
        sync_payload = json.loads(buf_sync.getvalue())

        buf_chk = io.StringIO()
        with contextlib.redirect_stdout(buf_chk):
            rc_chk = await pgm.run_cli(["objects", "check", *common])
        chk_payload = json.loads(buf_chk.getvalue())
        print(
            f"cli objects sync rc={rc_sync} written={len(sync_payload['written'])} | "
            f"objects check rc={rc_chk} in_sync={chk_payload['in_sync']}"
        )
        # => cli objects sync rc=0 written=7 | objects check rc=0 in_sync=True


async def run(pool: pg.Pool) -> None:
    await run_blue_green_deploy(pool)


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

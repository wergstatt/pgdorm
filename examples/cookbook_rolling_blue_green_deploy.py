# Cookbook: Rolling blue/green deploy with allow_newer_migrations and CLI drift checks.

import asyncio
import contextlib
import io
import json
import os
from pathlib import Path

import pgdorm as pgd
import pgdorm.migrate as pgdm
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Booking,
    BookingChannelType,
    BookingStatusType,
    Payment,
    PaymentMethodType,
)

SCHEMA = "ex_cookbook_rolling_blue_green_deploy"

DEPLOY_REGISTRY = pgd.Registry(
    *ACT1_TABLES,
    BookingStatusType,
    BookingChannelType,
    PaymentMethodType,
    Booking,
    Payment,
)

APP = pgdm.MigrationApp(
    DEPLOY_REGISTRY,
    migrations_dir=Path("migrations"),
)


async def run_blue_green_deploy(pool: pgd.Pool) -> None:
    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)

    # 1. Green pod provisions the schema and records baseline (m1) + expand-phase (m2) migrations.
    await pool.create_all(DEPLOY_REGISTRY)
    m1 = pgdm.Migration(version="20260801_000001", title="baseline_dormitory_v1", ops=())
    m2 = pgdm.Migration(version="20260802_000002", title="expand_folio_v2", ops=())
    applied = await pgdm.upgrade_schema(
        pool, [m1, m2], schema="desk", policy=pgdm.MigrationPolicy(schemas=APP.schemas)
    )
    print(f"green pod applied={[m.title for m in applied]}")
    # => green pod applied=['baseline_dormitory_v1', 'expand_folio_v2']

    # 2. Blue pod booting with [m1] fails strictly, then succeeds with allow_newer_migrations=True.
    try:
        await pgdm.upgrade_schema(
            pool, [m1], schema="desk", policy=pgdm.MigrationPolicy(schemas=APP.schemas)
        )
    except pgdm.HistoryDivergenceError:
        print("blue pod strict check: blocked by HistoryDivergenceError")
        # => blue pod strict check: blocked by HistoryDivergenceError

    rolled = await pgdm.upgrade_schema(
        pool,
        [m1],
        schema="desk",
        policy=pgdm.MigrationPolicy(schemas=APP.schemas, allow_newer_migrations=True),
    )
    print(f"blue pod allow_newer_migrations=True: applied={len(rolled)} (safe rolling boot)")
    # => blue pod allow_newer_migrations=True: applied=0 (safe rolling boot)

    # 3. Verify live database parity via both Python API and `pgdorm drift --json`.
    api_drift = await pgdm.check_drift(pool, tables=DEPLOY_REGISTRY, schema="desk")
    print(f"python drift check: in_sync={api_drift.in_sync}")
    # => python drift check: in_sync=True

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = await pgdm.run_cli(
            [
                "drift",
                "--dsn",
                dsn,
                "--app",
                f"{__name__}:APP",
                "--json",
            ]
        )
    payload = json.loads(buf.getvalue())
    print(f"cli drift rc={rc} in_sync={payload['in_sync']}")
    # => cli drift rc=3 in_sync=True


async def run(pool: pgd.Pool) -> None:
    await run_blue_green_deploy(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgdm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

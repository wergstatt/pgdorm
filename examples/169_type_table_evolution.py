# Lock-free TypeTable evolution: add, rename, and retire enum categories with zero DDL locks.

import asyncio
from decimal import Decimal
from enum import IntEnum

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col
from schema import DATABASE_URL

SCHEMA = "ex_type_table_evolution"


class SuiteTierV1(IntEnum):
    BUNK = 1
    VIP_POOL = 2
    HAMMOCK_LOFT = 3


class SuiteTierV2(IntEnum):
    BUNK = 1
    THERMAL_SUITE = 2
    HAMMOCK_LOFT = 3
    ICE_GROTTO = 4


class V1:
    class SuiteTierType(pg.TypeTable, enum=SuiteTierV1):
        suite_tier_type_id: Col[SuiteTierV1] = pg.pk()
        nightly_rate: Col[Decimal | None] = pg.col(default=None)


class V1Tables:
    class HostelSuite(pg.Table):
        hostel_suite_id: Col[int] = pg.pk(default=pg.identity())
        number: Col[str] = pg.col(unique=True)
        suite_tier_type_id: Col[SuiteTierV1] = pg.fk(V1.SuiteTierType.suite_tier_type_id)


class V2:
    class SuiteTierType(pg.TypeTable, enum=SuiteTierV2):
        suite_tier_type_id: Col[SuiteTierV2] = pg.pk()
        nightly_rate: Col[Decimal | None] = pg.col(default=None)


class V2Tables:
    class HostelSuite(pg.Table):
        hostel_suite_id: Col[int] = pg.pk(default=pg.identity())
        number: Col[str] = pg.col(unique=True)
        suite_tier_type_id: Col[SuiteTierV2] = pg.fk(V2.SuiteTierType.suite_tier_type_id)


async def add_and_rename_lock_free(pool: pg.Pool) -> None:
    # 1. Seed V1 categories and three active suites, plus per-category nightly rates.
    await pool.create_all(V1.SuiteTierType, V1Tables.HostelSuite)
    await pool.execute(
        pg.update(V1.SuiteTierType)
        .set(nightly_rate=Decimal("260.00"))
        .where(V1.SuiteTierType.suite_tier_type_id == SuiteTierV1.VIP_POOL)
    )
    await pool.execute(
        pg.insert_many(
            V1Tables.HostelSuite,
            [
                V1Tables.HostelSuite(number="101", suite_tier_type_id=SuiteTierV1.BUNK),
                V1Tables.HostelSuite(number="201", suite_tier_type_id=SuiteTierV1.VIP_POOL),
                V1Tables.HostelSuite(number="301", suite_tier_type_id=SuiteTierV1.HAMMOCK_LOFT),
            ],
        )
    )

    # 2. Plan V1 -> V2: adding ICE_GROTTO and renaming VIP_POOL -> THERMAL_SUITE is pure DML
    #    (SyncTypeTable, LockMode.NONE) — zero ALTER TYPE, zero ACCESS EXCLUSIVE lock.
    plan = await pgm.plan_migration(pool, (V2.SuiteTierType, V2Tables.HostelSuite))
    locks = sorted({step.lock_mode.name for step in plan.steps})
    print(f"evolution plan: steps={len(plan.steps)}, locks={locks}")
    # => evolution plan: steps=1, locks=['NONE']

    # 3. Apply the new category and immediately insert an ICE_GROTTO suite in the SAME tx!
    #    (Native PG ENUMs reject using a newly added value in the same tx with SQLSTATE 55P04.)
    async with pool.trace() as tr, pool.transaction() as tx:
        await tx.execute(
            pg.insert(V2.SuiteTierType).values(
                V2.SuiteTierType(
                    suite_tier_type_id=SuiteTierV2.ICE_GROTTO,
                    code="ice_grotto",
                    nightly_rate=Decimal("340.00"),
                )
            )
        )
        await tx.execute(
            pg.update(V2.SuiteTierType)
            .set(code="thermal_suite")
            .where(V2.SuiteTierType.suite_tier_type_id == SuiteTierV2.THERMAL_SUITE)
        )
        grotto = await tx.one(
            pg.insert(V2Tables.HostelSuite)
            .values(V2Tables.HostelSuite(number="401", suite_tier_type_id=SuiteTierV2.ICE_GROTTO))
            .returning(V2Tables.HostelSuite)
        )
    print(f"same-tx add+use: {grotto.number}={grotto.suite_tier_type_id.name} ({tr.rtts} RTTs)")
    # => same-tx add+use: 401=ICE_GROTTO (4 RTTs)

    # 4. Suite 201 still points to INT4 key 2 — now named THERMAL_SUITE with zero table rewrite.
    rows = await pool.all(
        pg.select(V2Tables.HostelSuite)
        .join(V2.SuiteTierType)
        .columns(V2Tables.HostelSuite.number, V2.SuiteTierType.code, V2.SuiteTierType.nightly_rate)
        .order_by(V2Tables.HostelSuite.number.asc())
    )
    board = ", ".join(f"{num}:{code}({rate or '-'})" for num, code, rate in rows)
    print(f"board: {board}")
    # => board: 101:bunk(-), 201:thermal_suite(260.00), 301:hammock_loft(-), 401:ice_grotto(340.00)


async def retire_category_safely(pool: pg.Pool) -> None:
    # 1. PostgreSQL's Foreign Key blocks retiring HAMMOCK_LOFT while suite 301 still references it.
    try:
        await pool.execute(
            pg.delete(V2.SuiteTierType).where(
                V2.SuiteTierType.suite_tier_type_id == SuiteTierV2.HAMMOCK_LOFT
            )
        )
    except pg.ForeignKeyViolationError as exc:
        print(f"orphan blocked: sqlstate={exc.sqlstate} table={exc.table_name}")
        # => orphan blocked: sqlstate=23503 table=hostel_suite

    # 2. Reassign suite 301 and DELETE HAMMOCK_LOFT atomically in 1 RTT — zero table rewrite.
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.add(
            pg.update(V2Tables.HostelSuite)
            .set(suite_tier_type_id=SuiteTierV2.THERMAL_SUITE)
            .where(V2Tables.HostelSuite.suite_tier_type_id == SuiteTierV2.HAMMOCK_LOFT)
        )
        pipe.add(
            pg.delete(V2.SuiteTierType).where(
                V2.SuiteTierType.suite_tier_type_id == SuiteTierV2.HAMMOCK_LOFT
            )
        )
    remaining = [
        code
        for (code,) in await pool.all(
            pg.select(V2.SuiteTierType)
            .columns(V2.SuiteTierType.code)
            .order_by(V2.SuiteTierType.suite_tier_type_id.asc())
        )
    ]
    print(f"retired HAMMOCK_LOFT in {tr.rtts} RTT; active={remaining}")
    # => retired HAMMOCK_LOFT in 1 RTT; active=['bunk', 'thermal_suite', 'ice_grotto']


async def run(pool: pg.Pool) -> None:
    await add_and_rename_lock_free(pool)
    await retire_category_safely(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

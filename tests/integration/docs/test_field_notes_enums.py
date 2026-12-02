"""Live PostgreSQL 18 verification for Field Note 2 (TypeTable vs. native ENUM evolution)."""

from decimal import Decimal
from enum import IntEnum

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col
from pgdorm.testing import TestDB


class _TierV1(IntEnum):
    BUNK = 1
    VIP_POOL = 2
    HAMMOCK_LOFT = 3


class _TierV2(IntEnum):
    BUNK = 1
    THERMAL_SUITE = 2
    HAMMOCK_LOFT = 3
    ICE_GROTTO = 4


class _V1:
    class FnTierType(pg.TypeTable, enum=_TierV1):
        fn_tier_type_id: Col[_TierV1] = pg.pk()
        nightly_rate: Col[Decimal | None] = pg.col(default=None)


class _V1Tables:
    class FnSuite(pg.Table):
        fn_suite_id: Col[int] = pg.pk(default=pg.identity())
        number: Col[str] = pg.col(unique=True)
        fn_tier_type_id: Col[_TierV1] = pg.fk(_V1.FnTierType.fn_tier_type_id)


class _V2:
    class FnTierType(pg.TypeTable, enum=_TierV2):
        fn_tier_type_id: Col[_TierV2] = pg.pk()
        nightly_rate: Col[Decimal | None] = pg.col(default=None)


class _V2Tables:
    class FnSuite(pg.Table):
        fn_suite_id: Col[int] = pg.pk(default=pg.identity())
        number: Col[str] = pg.col(unique=True)
        fn_tier_type_id: Col[_TierV2] = pg.fk(_V2.FnTierType.fn_tier_type_id)


@pytest.mark.pg("==18")
async def test_field_note_type_table_lock_free_evolution(pg_db: TestDB) -> None:
    await pg_db.create_all(_V1.FnTierType, _V1Tables.FnSuite)
    await pg_db.execute(
        pg.insert_many(
            _V1Tables.FnSuite,
            [
                _V1Tables.FnSuite(number="101", fn_tier_type_id=_TierV1.BUNK),
                _V1Tables.FnSuite(number="201", fn_tier_type_id=_TierV1.VIP_POOL),
                _V1Tables.FnSuite(number="301", fn_tier_type_id=_TierV1.HAMMOCK_LOFT),
            ],
        )
    )

    # 1. V1 -> V2 diff is a single lock-free SyncTypeTable step (LockMode.NONE).
    plan = await pgm.plan_migration(pg_db, (_V2.FnTierType, _V2Tables.FnSuite))
    assert len(plan.steps) == 1
    assert plan.steps[0].lock_mode is pgm.LockMode.NONE

    # 2. Add ICE_GROTTO, rename VIP_POOL -> thermal_suite, and use ICE_GROTTO in the same tx.
    async with pg_db.transaction() as tx:
        await tx.execute(
            pg.insert(_V2.FnTierType).values(
                _V2.FnTierType(
                    fn_tier_type_id=_TierV2.ICE_GROTTO,
                    code="ice_grotto",
                    nightly_rate=Decimal("340.00"),
                )
            )
        )
        await tx.execute(
            pg.update(_V2.FnTierType)
            .set(code="thermal_suite")
            .where(_V2.FnTierType.fn_tier_type_id == _TierV2.THERMAL_SUITE)
        )
        grotto = await tx.one(
            pg.insert(_V2Tables.FnSuite)
            .values(_V2Tables.FnSuite(number="401", fn_tier_type_id=_TierV2.ICE_GROTTO))
            .returning(_V2Tables.FnSuite)
        )
    assert grotto.fn_tier_type_id is _TierV2.ICE_GROTTO

    # 3. Retiring HAMMOCK_LOFT while referenced fails with 23503 (ForeignKeyViolationError).
    with pytest.raises(pg.ForeignKeyViolationError) as exc_info:
        await pg_db.execute(
            pg.delete(_V2.FnTierType).where(_V2.FnTierType.fn_tier_type_id == _TierV2.HAMMOCK_LOFT)
        )
    assert exc_info.value.sqlstate == "23503"

    # 4. Reassign + DELETE HAMMOCK_LOFT in 1 RTT with zero table rewrite.
    async with pg_db.trace() as tr, pg_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.add(
            pg.update(_V2Tables.FnSuite)
            .set(fn_tier_type_id=_TierV2.THERMAL_SUITE)
            .where(_V2Tables.FnSuite.fn_tier_type_id == _TierV2.HAMMOCK_LOFT)
        )
        pipe.add(
            pg.delete(_V2.FnTierType).where(_V2.FnTierType.fn_tier_type_id == _TierV2.HAMMOCK_LOFT)
        )
    assert tr.rtts == 1
    codes = [
        c
        for (c,) in await pg_db.all(
            pg.select(_V2.FnTierType)
            .columns(_V2.FnTierType.code)
            .order_by(_V2.FnTierType.fn_tier_type_id.asc())
        )
    ]
    assert codes == ["bunk", "thermal_suite", "ice_grotto"]

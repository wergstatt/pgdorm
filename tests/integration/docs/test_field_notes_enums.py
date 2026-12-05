"""Live PostgreSQL 18 verification for Field Note 2 (TypeTable vs. native ENUM evolution)."""

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col
from pgdorm.testing import TestDB


class _V1:
    class FnTierType(pg.TypeTable, schema="public"):
        BUNK = 1
        VIP_POOL = 2
        HAMMOCK_LOFT = 3


class _V1Tables:
    class FnSuite(pg.Table, schema="public"):
        fn_suite_id: Col[int] = pg.pk(default=pg.identity())
        number: Col[str] = pg.col(unique=True)
        fn_tier_type_id: Col[_V1.FnTierType]


class _V2:
    class FnTierType(pg.TypeTable, schema="public"):
        BUNK = 1
        VIP_POOL = 2
        HAMMOCK_LOFT = 3
        ICE_GROTTO = 4


class _V2Tables:
    class FnSuite(pg.Table, schema="public"):
        fn_suite_id: Col[int] = pg.pk(default=pg.identity())
        number: Col[str] = pg.col(unique=True)
        fn_tier_type_id: Col[_V2.FnTierType]


class _V3:
    class FnTierType(pg.TypeTable, schema="public"):
        BUNK = 1
        HAMMOCK_LOFT = 3
        ICE_GROTTO = 4


class _V3Tables:
    class FnSuite(pg.Table, schema="public"):
        fn_suite_id: Col[int] = pg.pk(default=pg.identity())
        number: Col[str] = pg.col(unique=True)
        fn_tier_type_id: Col[_V3.FnTierType]


@pytest.mark.pg("==18")
async def test_field_note_type_table_lock_free_evolution(pg_db: TestDB) -> None:
    await pg_db.create_all(_V1.FnTierType, _V1Tables.FnSuite)
    await pg_db.execute(
        pg.insert_many(
            _V1Tables.FnSuite,
            [
                _V1Tables.FnSuite(number="101", fn_tier_type_id=_V1.FnTierType.BUNK),
                _V1Tables.FnSuite(number="201", fn_tier_type_id=_V1.FnTierType.VIP_POOL),
                _V1Tables.FnSuite(number="301", fn_tier_type_id=_V1.FnTierType.HAMMOCK_LOFT),
            ],
        )
    )

    # 1. V1 -> V2 diff is a single lock-free SyncTypeTable step (LockMode.NONE).
    plan = await pgm.plan_migration(pg_db, (_V2.FnTierType, _V2Tables.FnSuite))
    assert len(plan.steps) == 1
    assert plan.steps[0].lock_mode is pgm.LockMode.NONE

    await pgm.sync_schema(pg_db, (_V2.FnTierType, _V2Tables.FnSuite), title="add_ice_grotto")
    grotto = await pg_db.one(
        pg.insert(_V2Tables.FnSuite)
        .values(_V2Tables.FnSuite(number="401", fn_tier_type_id=_V2.FnTierType.ICE_GROTTO))
        .returning(_V2Tables.FnSuite)
    )
    assert grotto.fn_tier_type_id is _V2.FnTierType.ICE_GROTTO

    # 2. Removing VIP_POOL while suite 201 references it is blocked by PostgreSQL's FK!
    with pytest.raises(pg.RestrictViolationError):
        await pgm.sync_schema(pg_db, (_V3.FnTierType, _V3Tables.FnSuite), title="retire_blocked")

    # 3. Reassign suite 201 and sync V3 to prune VIP_POOL cleanly.
    await pg_db.execute(
        pg.update(_V2Tables.FnSuite)
        .set(fn_tier_type_id=_V2.FnTierType.HAMMOCK_LOFT)
        .where(_V2Tables.FnSuite.fn_tier_type_id == _V2.FnTierType.VIP_POOL)
    )
    await pgm.sync_schema(pg_db, (_V3.FnTierType, _V3Tables.FnSuite), title="retire_vip_pool")
    remaining = await pg_db.all(pg.select(_V3.FnTierType).order_by(_V3.FnTierType.pk.asc()))
    assert [r.code for r in remaining] == ["bunk", "hammock_loft", "ice_grotto"]

from dataclasses import replace

import pytest

import pgdorm as pg
from pgdorm.migrate import (
    Migration,
    MigrationPolicy,
    SchemaSnapshot,
    check_drift,
    diff_snapshots,
    introspect_schema,
    scaffold_models,
    snapshot_from_tables,
    upgrade_schema,
)
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Region

pytestmark = pytest.mark.integration


async def test_deferrable_initially_deferred_allows_child_before_parent(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)

    # Child referencing a parent inserted later in the same tx commits cleanly (DEFERRABLE DEFERRED)
    async with pg_db.transaction() as tx:
        await tx.insert(Region(region_id=1, code="SUB", name="sub-region", parent_region_id=10))
        await tx.insert(Region(region_id=10, code="TOP", name="top-region"))

    rows = await pg_db.all(pg.select(Region).where(Region.region_id == 1))
    assert len(rows) == 1
    assert rows[0].parent_region_id == 10

    # Omitting the referenced parent fails with ForeignKeyViolationError at COMMIT
    with pytest.raises(pg.ForeignKeyViolationError):
        async with pg_db.transaction() as tx:
            await tx.insert(Region(region_id=2, code="ORP", name="orphan", parent_region_id=999))


async def test_deferrable_initially_immediate_checks_immediately(pg_db: TestDB) -> None:
    class ImmediateChild(pg.Table, schema="core"):
        immediate_child_id: pg.Col[int] = pg.pk()
        region_id: pg.Col[int] = pg.fk(
            Region.region_id,
            deferrable=True,
            initially_deferred=False,
            on_delete=pg.enums.OnDelete.NO_ACTION,
        )

    await pg_db.create_all(Region, ImmediateChild)

    async with pg_db.transaction() as tx:
        with pytest.raises(pg.ForeignKeyViolationError):
            await tx.insert(ImmediateChild(immediate_child_id=1, region_id=404))


async def test_deferrable_fk_introspect_scaffold_and_upgrade_roundtrip(pg_db: TestDB) -> None:
    schema = "core"
    await pg_db.create_all(Region, Dormitory)

    live_v1 = await introspect_schema(pg_db, schema=schema)
    fk_v1 = live_v1.tables["dormitory"].foreign_keys[0]
    assert fk_v1.deferrable is False
    assert fk_v1.initially_deferred is False

    # Upgrade NOT DEFERRABLE -> DEFERRABLE INITIALLY DEFERRED (online 2-phase NOT VALID + VALIDATE)
    target_v2 = SchemaSnapshot(
        schema=schema,
        tables={
            "region": live_v1.tables["region"],
            "dormitory": replace(
                live_v1.tables["dormitory"],
                foreign_keys=(replace(fk_v1, deferrable=True, initially_deferred=True),),
            ),
        },
    )
    ops_up = diff_snapshots(live_v1, target_v2)
    assert len(ops_up) >= 2
    m_up = Migration(version="20261203_aaaaaa", title="defer_fk", ops=ops_up)
    await upgrade_schema(
        pg_db, [m_up], schema=schema, allow_breaking=True, policy=MigrationPolicy(online=True)
    )

    live_v2 = await introspect_schema(pg_db, schema=schema)
    fk_v2 = live_v2.tables["dormitory"].foreign_keys[0]
    assert fk_v2.deferrable is True
    assert fk_v2.initially_deferred is True
    assert fk_v2.validated is True
    assert diff_snapshots(live_v2, target_v2) == ()

    # Scaffold -> exec -> check_drift has zero residual drift
    code = scaffold_models(live_v2).code
    assert "deferrable=True, initially_deferred=True" in code
    ns: dict[str, object] = {}
    exec(compile(code, "<scaffold>", "exec"), ns)
    scaffolded_tables = [
        v
        for v in ns.values()
        if isinstance(v, type) and issubclass(v, pg.Table) and v is not pg.Table
    ]
    drift = await check_drift(pg_db, tables=scaffolded_tables, schema=schema)
    assert drift.in_sync

    # Downgrade back to NOT DEFERRABLE
    ops_down = diff_snapshots(live_v2, live_v1)
    m_down = Migration(version="20261203_aaaaab", title="undefer_fk", ops=ops_down)
    await upgrade_schema(
        pg_db,
        [m_up, m_down],
        schema=schema,
        allow_breaking=True,
        policy=MigrationPolicy(online=True),
    )
    live_v3 = await introspect_schema(pg_db, schema=schema)
    fk_v3 = live_v3.tables["dormitory"].foreign_keys[0]
    assert fk_v3.deferrable is False
    assert fk_v3.initially_deferred is False
    expected_fks = (
        snapshot_from_tables(Region, Dormitory, schema=schema).tables["dormitory"].foreign_keys
    )
    assert expected_fks == (fk_v3,)

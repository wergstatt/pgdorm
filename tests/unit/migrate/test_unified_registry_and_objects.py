"""Unit tests for unified pg.Registry, PolicySnapshot, baseline guards, and MigrationPolicy."""

from dataclasses import replace

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    Region,
    Room,
    RoomCategoryType,
    SecurityDeskLog,
    StageGuestFeed,
)

pytestmark = pytest.mark.unit


def test_unified_registry_and_migration_app_guards() -> None:
    reg = pg.Registry(
        Region,
        Dormitory,
        RoomCategoryType,
        Room,
    )
    assert reg.tables == (Region, Dormitory, RoomCategoryType, Room)
    assert reg.schemas() == ("core", "ops")
    assert pg.Registry().schemas(default_schema="app") == ("app",)

    prev_frozen = {t: t.__pg_frozen__ for t in reg.tables}
    try:
        frozen = reg.freeze()
        assert frozen.tables == reg.tables
        assert frozen.schemas() == ("core", "ops")
        assert frozen.get("dormitory", schema="core") is Dormitory
        assert "<svg" in frozen.to_svg_erd()

        with pytest.raises(pg.SchemaLintError, match="already-frozen"):
            reg.register(Guest)
        with pytest.raises(pg.SchemaLintError, match="concrete"):
            pg.Registry(SecurityDeskLog)

        # MigrationApp auto-infers schemas from Registry and validates positional arg
        app = pgm.MigrationApp(reg, tables=(StageGuestFeed,))
        assert app.schemas == ("core", "ops")

        with pytest.raises(TypeError, match="MigrationApp positional argument"):
            pgm.MigrationApp((Room,))  # ty: ignore[invalid-argument-type]
        with pytest.raises(ValueError, match="at least one"):
            pgm.MigrationApp(tables=(Room,))

        # Guided TypeError on bare tuple/list and mixed Registry+table in snapshot_from_tables
        with pytest.raises(TypeError, match="bare tuple"):
            pgm.snapshot_from_tables((Room,), schema="core")  # ty: ignore[invalid-argument-type]
        with pytest.raises(TypeError, match=r"either a single pg\.Registry"):
            pgm.snapshot_from_tables(reg, Guest, schema="core")
        assert pgm.snapshot_from_tables(frozen, schema="core").tables
    finally:
        for tbl, was_frozen in prev_frozen.items():
            tbl.__pg_frozen__ = was_frozen


def test_single_non_public_schema_emits_create_schema() -> None:
    desired = pgm.snapshot_from_tables(Region, schema="core")
    assert desired.schemas == ("core",)

    empty = pgm.SchemaSnapshot(schema="core", tables={})
    ops = pgm.diff_snapshots(empty, desired)
    assert ops[0] == pgm.CreateSchema(schema="core", if_not_exists=True)
    assert pgm.diff_snapshots(desired, desired) == ()


def test_full_policy_snapshot_ddl_serialization_and_hash() -> None:
    pol = pgm.PolicySnapshot(
        name="tenant_insert",
        permissive=False,
        cmd="INSERT",
        roles=("app_writer", "PUBLIC"),
        using_sql=None,
        with_check_sql="dormitory_id > 0",
    )
    assert pgm.PolicySnapshot.from_dict(pol.to_dict()) == pol

    # Legacy list[str] and full dict policy snapshots both deserialize cleanly
    legacy_tbl = pgm.TableSnapshot.from_dict(
        {
            "name": "guest",
            "columns": [{"name": "guest_id", "pg_type": "bigint", "primary_key": True}],
            "policies": ["legacy_p", pol.to_dict()],
        }
    )
    assert legacy_tbl.policies == (pgm.PolicySnapshot(name="legacy_p"), pol)

    op = pgm.CreatePolicy(
        table="desk.guest",
        name="tenant_insert",
        with_check_sql="dormitory_id > 0",
        cmd="INSERT",
        permissive=False,
        roles=("app_writer", "PUBLIC"),
    )
    plan = pgm.compile_plan((op,), schema="desk", title="add_policy")
    sql = plan.steps[0].sql or ""
    assert "AS RESTRICTIVE" in sql
    assert "FOR INSERT" in sql
    assert "TO app_writer, PUBLIC" in sql
    assert "WITH CHECK (dormitory_id > 0)" in sql
    assert "USING" not in sql

    with pytest.raises(ValueError, match="requires at least one of"):
        pgm.compile_plan((pgm.CreatePolicy(table="guest", name="bad"),), schema="desk")
    with pytest.raises(ValueError, match="invalid RLS policy command"):
        pgm.compile_plan(
            (pgm.CreatePolicy(table="guest", name="bad", using_sql="true", cmd="TRUNCATE"),),
            schema="desk",
        )

    snap0 = pgm.snapshot_from_tables(Guest, schema="desk")
    guest_tbl = snap0.tables["guest"]
    snap1 = pgm.SchemaSnapshot(
        schema="desk",
        schemas=snap0.schemas,
        tables={"guest": replace(guest_tbl, policies=(pol,))},
    )
    assert snap0.canonical_hash != snap1.canonical_hash


def test_migration_policy_defaults() -> None:
    pol = pgm.MigrationPolicy()
    assert pol.online is True
    assert pol.verify_checksums is True
    assert pol.allow_newer_migrations is False

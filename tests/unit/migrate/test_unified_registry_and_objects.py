"""Unit tests for unified pg.Registry, PolicySnapshot, baseline guards, and MigrationPolicy."""

from dataclasses import replace

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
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
    reg = pgd.Registry(
        Region,
        Dormitory,
        RoomCategoryType,
        Room,
    )
    assert reg.tables == (Region, Dormitory, RoomCategoryType, Room)
    assert reg.schemas() == ("core", "ops")
    assert pgd.Registry().schemas(default_schema="app") == ("app",)

    prev_frozen = {t: t.__pg_frozen__ for t in reg.tables}
    try:
        frozen = reg.freeze()
        assert frozen.tables == reg.tables
        assert frozen.schemas() == ("core", "ops")
        assert frozen.get("dormitory", schema="core") is Dormitory
        assert "<svg" in frozen.to_svg_erd()

        with pytest.raises(pgd.errors.SchemaLintError, match="already-frozen"):
            reg.register(Guest)
        with pytest.raises(pgd.errors.SchemaLintError, match="concrete"):
            pgd.Registry(SecurityDeskLog)

        # MigrationApp auto-infers schemas from Registry and validates positional arg
        app = pgdm.MigrationApp(reg, tables=(StageGuestFeed,))
        assert app.schemas == ("core", "ops")

        with pytest.raises(TypeError, match="MigrationApp positional argument"):
            pgdm.MigrationApp((Room,))  # ty: ignore[invalid-argument-type]
        with pytest.raises(ValueError, match="at least one"):
            pgdm.MigrationApp(tables=(Room,))

        # Eager validation of MigrationApp(tables=...): reject str/bytes, non-sequence,
        # non-Table elements, and abstract Table/TypeTable classes.
        with pytest.raises(TypeError, match="not str"):
            pgdm.MigrationApp(tables="desk", schema="desk")  # ty: ignore[invalid-argument-type]
        with pytest.raises(TypeError, match="not bytes"):
            pgdm.MigrationApp(tables=b"desk", schema="desk")  # ty: ignore[invalid-argument-type]
        with pytest.raises(TypeError, match="got int"):
            pgdm.MigrationApp(tables=123, schema="desk")  # ty: ignore[invalid-argument-type]
        with pytest.raises(TypeError, match="concrete Table or TypeTable subclasses"):
            pgdm.MigrationApp(tables=(int,), schema="desk")  # ty: ignore[invalid-argument-type]
        with pytest.raises(TypeError, match="abstract SecurityDeskLog"):
            pgdm.MigrationApp(tables=(SecurityDeskLog,), schema="desk")
        with pytest.raises(TypeError, match="abstract Table"):
            pgdm.MigrationApp(tables=pgd.Table, schema="desk")
        with pytest.raises(TypeError, match="abstract TypeTable"):
            pgdm.MigrationApp(tables=(pgd.TypeTable,), schema="desk")

        # Guided TypeError on bare tuple/list and mixed Registry+table in snapshot_from_tables
        with pytest.raises(TypeError, match="bare tuple"):
            pgdm.snapshot_from_tables((Room,), schema="core")
        with pytest.raises(TypeError, match=r"either a single pg\.Registry"):
            pgdm.snapshot_from_tables(reg, Guest, schema="core")
        assert pgdm.snapshot_from_tables(frozen, schema="core").tables
    finally:
        for tbl, was_frozen in prev_frozen.items():
            tbl.__pg_frozen__ = was_frozen


def test_single_non_public_schema_emits_create_schema() -> None:
    desired = pgdm.snapshot_from_tables(Region, schema="core")
    assert desired.schemas == ("core",)

    empty = pgdm.SchemaSnapshot(schema="core", tables={})
    ops = pgdm.diff_snapshots(empty, desired)
    assert ops[0] == pgdm.CreateSchema(schema="core", if_not_exists=True)
    assert pgdm.diff_snapshots(desired, desired) == ()


def test_full_policy_snapshot_ddl_serialization_and_hash() -> None:
    pol = pgdm.PolicySnapshot(
        name="tenant_insert",
        permissive=False,
        cmd=pgdm.enums.PolicyCmd.INSERT,
        roles=("app_writer", "PUBLIC"),
        using_sql=None,
        with_check_sql="dormitory_id > 0",
    )
    assert pgdm.PolicySnapshot.from_dict(pol.to_dict()) == pol

    # Legacy list[str] and full dict policy snapshots both deserialize cleanly
    legacy_tbl = pgdm.TableSnapshot.from_dict(
        {
            "name": "guest",
            "columns": [{"name": "guest_id", "pg_type": "bigint", "primary_key": True}],
            "policies": ["legacy_p", pol.to_dict()],
        }
    )
    assert legacy_tbl.policies == (pgdm.PolicySnapshot(name="legacy_p"), pol)

    op = pgdm.CreatePolicy(
        table=Dormitory,
        name="tenant_insert",
        with_check=Dormitory.dormitory_id > 0,
        cmd="INSERT",
        permissive=False,
        roles=("app_writer", "PUBLIC"),
    )
    assert op.table == "core.dormitory"
    plan = pgdm.compile_plan((op,), schema="desk", title="add_policy")
    sql = plan.steps[0].sql or ""
    assert "ON core.dormitory" in sql
    assert "AS RESTRICTIVE" in sql
    assert "FOR INSERT" in sql
    assert "TO app_writer, PUBLIC" in sql
    assert "WITH CHECK (dormitory_id > 0)" in sql
    assert "USING" not in sql

    # Typed Table + Expr inputs across RLS and constraint ops (using pg.constraint_name!)
    fk_room_dorm = pgd.constraint_name(Room, Room.dormitory_id, kind=pgd.enums.ConstraintKind.FK)
    rls_plan = pgdm.compile_plan(
        (
            pgdm.EnableRls(table=Dormitory, force=False),
            pgdm.ForceRls(table=Dormitory, force=True),
            pgdm.ForceRls(table=Dormitory, force=False),
            pgdm.DisableRls(table=Dormitory),
            pgdm.DropPolicy(table=Dormitory, name="tenant_insert"),
            pgdm.AlterConstraintEnforced(table=Room, name=fk_room_dorm, enforced=False),
            pgdm.AlterConstraintEnforced(table=Room, name=fk_room_dorm, enforced=True),
        ),
        schema="public",
    )
    rls_sqls = [s.sql or "" for s in rls_plan.steps]
    assert "ALTER TABLE core.dormitory\n  ENABLE ROW LEVEL SECURITY" in rls_sqls
    assert "ALTER TABLE core.dormitory\n  FORCE ROW LEVEL SECURITY" in rls_sqls
    assert "ALTER TABLE core.dormitory\n  NO FORCE ROW LEVEL SECURITY" in rls_sqls
    assert "ALTER TABLE core.dormitory\n  DISABLE ROW LEVEL SECURITY" in rls_sqls
    assert "DROP POLICY IF EXISTS tenant_insert ON core.dormitory" in rls_sqls
    assert f"ALTER TABLE ops.room\n  ALTER CONSTRAINT {fk_room_dorm} NOT ENFORCED" in rls_sqls
    assert f"ALTER TABLE ops.room\n  ALTER CONSTRAINT {fk_room_dorm} ENFORCED" in rls_sqls

    # Schema-less Table resolves to bare table name so schema override applies
    pub_op = pgdm.EnableRls(table=StageGuestFeed, force=False)
    assert pub_op.table == "stage_guest_feed"
    pub_pol = pgdm.CreatePolicy(
        table=StageGuestFeed,
        name="pub_iso",
        using=StageGuestFeed.peanut_points
        == pgd.cast(pgd.func("current_setting", "app.tenant_id", True, returns=str), int),
    )
    assert (
        pub_pol.using_sql
        == "peanut_points = (SELECT cast(current_setting('app.tenant_id', TRUE) AS BIGINT))"
    )

    # TypeTable subclasses are accepted by TableRef; bare base classes and abstract tables rejected
    assert pgdm.EnableRls(table=RoomCategoryType).table == "core.room_category_type"

    # Validation: raw string predicate, abstract table, bare base classes, and invalid refs fail
    for bad_tbl in (pgd.Table, pgd.TypeTable, 123):
        with pytest.raises(
            TypeError, match=r"Expected a pg\.Table or pg\.TypeTable subclass or str"
        ):
            pgdm.EnableRls(table=bad_tbl)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"requires a typed pg\.Expr"):
        pgdm.CreatePolicy(table=Dormitory, name="raw", using="true")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.SchemaLintError, match="abstract Table"):
        pgdm.EnableRls(table=SecurityDeskLog)
    for kwargs, match in (
        ({"name": "bad"}, "requires at least one of"),
        ({"name": "bad", "using": pgd.lit(True), "cmd": "TRUNCATE"}, "invalid RLS policy command"),
    ):
        with pytest.raises(ValueError, match=match):
            pgdm.compile_plan((pgdm.CreatePolicy(table="guest", **kwargs),), schema="desk")  # ty: ignore[invalid-argument-type]

    snap0 = pgdm.snapshot_from_tables(Guest, schema="desk")
    guest_tbl = snap0.tables["guest"]
    snap1 = pgdm.SchemaSnapshot(
        schema="desk",
        schemas=snap0.schemas,
        tables={"guest": replace(guest_tbl, policies=(pol,))},
    )
    assert snap0.canonical_hash != snap1.canonical_hash


def test_migration_policy_defaults() -> None:
    pol = pgdm.MigrationPolicy()
    assert pol.online is True
    assert pol.verify_checksums is True
    assert pol.allow_newer_migrations is False

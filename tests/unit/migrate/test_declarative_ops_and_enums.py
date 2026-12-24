"""Unit tests for StrEnum snapshot validation, declarative model ops, and MigrationApp.policy."""

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import (
    DefaultPrivilegeObject,
    IndexMethod,
    IndexOrder,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
    UniqueNulls,
)
from pgdorm.migrate._catalog import (
    MigrationEventTypeEnum,
    MigrationModeEnum,
    MigrationStatusEnum,
)
from pgdorm.migrate._exec import ManagedScope, PlanExecutionSpec, StepRecordEvent, resolve_target
from pgdorm.migrate.enums import CollationProvider, GrantTargetKind
from tests.test_support.dorm import Dormitory, Region, Room
from tests.test_support.rbac_fixtures import APP_ROLE

pytestmark = pytest.mark.unit


def test_snapshot_strenum_validation_and_from_dict_coercion() -> None:
    part = pgdm.PartitionSnapshot.from_dict({"strategy": "HASH", "columns": ["region_id"]})
    assert part.strategy is PartitionStrategy.HASH

    with pytest.raises(TypeError, match="strategy must be a PartitionStrategy"):
        pgdm.PartitionSnapshot(strategy="range", columns=("ts",))  # ty: ignore[invalid-argument-type]

    idx = pgdm.IndexSnapshot.from_dict(
        {
            "name": "ix_room_custom",
            "columns": ["code", "max_guests"],
            "column_orders": ["ASC", "DESC NULLS LAST"],
            "using": "BTREE",
        }
    )
    assert idx.using is IndexMethod.BTREE
    assert idx.column_orders == (IndexOrder.ASC, IndexOrder.DESC_NULLS_LAST)
    idx_enum = pgdm.IndexSnapshot.from_dict(
        {"name": "ix_enum_ord", "columns": ["name"], "column_orders": [IndexOrder.DESC]}
    )
    assert idx_enum.column_orders == (IndexOrder.DESC,)

    ext_idx = pgdm.IndexSnapshot(name="ix_room_hnsw", columns=("code",), using="HNSW")
    assert ext_idx.using == "hnsw"
    with pytest.raises(TypeError, match="IndexOrder"):
        pgdm.IndexSnapshot(
            name="ix_bad",
            columns=("code",),
            column_orders=("DESC",),  # ty: ignore[invalid-argument-type]
        )

    ex = pgdm.ExcludeSnapshot.from_dict(
        {"name": "ex_room", "using": "GIST", "elements": [["code", "="]]}
    )
    assert ex.using is IndexMethod.GIST
    ex_custom = pgdm.ExcludeSnapshot(name="ex_room_sp", using="SPGIST", elements=(("code", "="),))
    assert ex_custom.using == "spgist"

    pol = pgdm.PolicySnapshot.from_dict({"name": "p_sel", "cmd": "select", "using_sql": "true"})
    assert pol.cmd is PolicyCmd.SELECT
    with pytest.raises(TypeError, match="cmd must be a PolicyCmd"):
        pgdm.PolicySnapshot(name="p_bad", cmd="SELECT")  # ty: ignore[invalid-argument-type]

    grant = pgdm.GrantSnapshot.from_dict(
        {
            "role": "app_user",
            "target_kind": "TABLE",
            "schema": "core",
            "table": "room",
            "privileges": ["select", "INSERT"],
        }
    )
    assert grant.target_kind is GrantTargetKind.TABLE
    assert grant.privileges == (Privilege.SELECT, Privilege.INSERT)
    with pytest.raises(TypeError, match="target_kind must be a GrantTargetKind"):
        pgdm.GrantSnapshot(
            role="app_user",
            target_kind="table",  # ty: ignore[invalid-argument-type]
            schema="core",
            table="room",
            privileges=(Privilege.SELECT,),
        )
    with pytest.raises(TypeError, match="privileges must be a Privilege"):
        pgdm.GrantSnapshot(
            role="app_user",
            target_kind=GrantTargetKind.TABLE,
            schema="core",
            table="room",
            privileges=("SELECT",),  # ty: ignore[invalid-argument-type]
        )

    coll = pgdm.CreateCollation(schema="core", name="ci_text", locale="und-u-ks-level2")
    assert coll.provider is CollationProvider.ICU
    coll_libc = pgdm.CreateCollation(
        schema="core", name="c_libc", provider=CollationProvider.LIBC, locale="C"
    )
    assert coll_libc.provider is CollationProvider.LIBC
    with pytest.raises(TypeError, match="provider must be a CollationProvider"):
        pgdm.CreateCollation(
            schema="core",
            name="bad",
            provider="icu",  # ty: ignore[invalid-argument-type]
            locale="und",
        )


def test_declarative_model_constraints_and_indexes_in_migration_ops() -> None:
    # AddCheck accepts pg.Check and optional explicit name override
    chk_op = pgdm.AddCheck(table=Room, check=pgd.Check(Room.max_guests > 0))
    assert chk_op.check.name.startswith("ck__room__")
    assert "max_guests" in chk_op.check.expr_sql
    assert chk_op.check.enforced is True

    chk_named = pgdm.AddCheck(
        table=Room, check=pgd.Check(Room.max_guests > 0, enforced=False), name="ck_room_positive"
    )
    assert chk_named.check.name == "ck_room_positive"
    assert chk_named.check.enforced is False
    chk_snap_renamed = pgdm.AddCheck(
        table=Room,
        check=pgdm.CheckSnapshot(name="old_ck", expr_sql="max_guests > 0"),
        name="new_ck",
    )
    assert chk_snap_renamed.check.name == "new_ck"
    with pytest.raises(TypeError, match=r"CheckSnapshot or pg\.Check"):
        pgdm.AddCheck(table=Room, check="max_guests > 0")  # ty: ignore[invalid-argument-type]

    # AddUnique accepts pg.Unique with UniqueNulls and optional explicit name override
    uq_op = pgdm.AddUnique(
        table=Room,
        unique=pgd.Unique(Room.dormitory_id, Room.number, nulls=UniqueNulls.NOT_DISTINCT),
    )
    assert uq_op.unique.columns == ("dormitory_id", "number")
    assert uq_op.unique.nulls_not_distinct is True
    uq_named = pgdm.AddUnique(
        table=Room,
        unique=pgd.Unique(Room.dormitory_id, Room.number),
        name="uq_room_dorm_number",
    )
    assert uq_named.unique.name == "uq_room_dorm_number"
    uq_snap_renamed = pgdm.AddUnique(
        table=Room,
        unique=pgdm.UniqueSnapshot(name="old_uq", columns=("number",)),
        name="new_uq",
    )
    assert uq_snap_renamed.unique.name == "new_uq"
    with pytest.raises(TypeError, match=r"UniqueSnapshot or pg\.Unique"):
        pgdm.AddUnique(table=Room, unique=("number",))  # ty: ignore[invalid-argument-type]

    # AddExclude accepts pg.Exclude (builtin and custom IndexAccessMethod)
    ex_op = pgdm.AddExclude(
        table=Room,
        exclude=pgd.Exclude(
            (Room.dormitory_id, "="),
            using=IndexMethod.GIST,
            where=Room.max_guests > 0,
        ),
    )
    assert ex_op.exclude.using is IndexMethod.GIST
    assert ex_op.exclude.elements == (("dormitory_id", "="),)
    assert ex_op.exclude.where_sql is not None

    custom_am = pgd.IndexAccessMethod("spgist")
    ex_custom = pgdm.AddExclude(
        table=Room,
        exclude=pgd.Exclude((Room.number, "="), using=custom_am),
        name="ex_room_custom_am",
    )
    assert ex_custom.exclude.name == "ex_room_custom_am"
    assert ex_custom.exclude.using == "spgist"
    ex_snap_renamed = pgdm.AddExclude(
        table=Room,
        exclude=pgdm.ExcludeSnapshot(name="old_ex", elements=(("number", "="),)),
        name="new_ex",
    )
    assert ex_snap_renamed.exclude.name == "new_ex"
    with pytest.raises(TypeError, match=r"ExcludeSnapshot or pg\.Exclude"):
        pgdm.AddExclude(table=Room, exclude="bad")  # ty: ignore[invalid-argument-type]

    # CreateIndex accepts pg.Index with cols, Index.desc/asc (nulls/opclass), exprs, include, where
    ix_op = pgdm.CreateIndex(
        table=Room,
        index=pgd.Index(
            Room.number,
            pgd.Index.desc(Room.max_guests, nulls_last=True),
            include=(Room.dormitory_id,),
            where=Room.max_guests > 0,
        ),
    )
    assert ix_op.index.columns == ("number", "max_guests")
    assert ix_op.index.column_orders == (IndexOrder.ASC, IndexOrder.DESC_NULLS_LAST)
    assert ix_op.index.include == ("dormitory_id",)
    assert ix_op.index.where_sql is not None

    ix_expr = pgdm.CreateIndex(
        table=Room,
        index=pgd.Index(
            pgd.func("lower", Room.number),
            pgd.Index.asc(
                pgd.func("upper", Room.number), nulls_first=True, opclass="text_pattern_ops"
            ),
            using=custom_am,
            unique=UniqueNulls.NOT_DISTINCT,
        ),
        name="ix_room_exprs",
    )
    assert ix_expr.index.name == "ix_room_exprs"
    assert ix_expr.index.using == "spgist"
    assert ix_expr.index.unique is True
    assert ix_expr.index.nulls_not_distinct is True
    assert ix_expr.index.column_orders == (IndexOrder.ASC, IndexOrder.ASC_NULLS_FIRST)
    assert ix_expr.index.opclasses == (None, "text_pattern_ops")
    assert len(ix_expr.index.exprs) == 2

    ix_snap_renamed = pgdm.CreateIndex(
        table=Room,
        index=pgdm.IndexSnapshot(name="old_ix", columns=("number",)),
        name="new_ix",
    )
    assert ix_snap_renamed.index.name == "new_ix"
    with pytest.raises(TypeError, match=r"IndexSnapshot or pg\.Index"):
        pgdm.CreateIndex(table=Room, index="ix_bad")  # ty: ignore[invalid-argument-type]

    plan = pgdm.compile_plan(
        (chk_op, chk_named, uq_op, ex_op, ix_op, ix_expr), schema="core", online=False
    )
    sqls = "\n".join(s.sql or "" for s in plan.steps)
    assert "ADD CONSTRAINT ck_room_positive CHECK" in sqls
    assert "NOT ENFORCED" in sqls
    assert "UNIQUE NULLS NOT DISTINCT" in sqls
    assert "EXCLUDE USING gist" in sqls
    assert "CREATE UNIQUE INDEX IF NOT EXISTS ix_room_exprs" in sqls


def test_declarative_create_policy_rbac_enums_and_migration_app_policy() -> None:
    decl_pol = pgd.Policy(
        "dorm_select_app",
        using=Dormitory.dormitory_id > 0,
        cmd=PolicyCmd.SELECT,
        roles=(APP_ROLE,),
    )
    op_from_model = pgdm.CreatePolicy(table=Dormitory, policy=decl_pol)
    assert op_from_model.table == "core.dormitory"
    assert op_from_model.name == "dorm_select_app"
    assert op_from_model.cmd is PolicyCmd.SELECT
    assert op_from_model.permissive is True
    assert op_from_model.roles == ("app_user",)
    assert op_from_model.using_sql is not None
    assert op_from_model.with_check_sql is None

    op_from_snap = pgdm.CreatePolicy(table=Dormitory, policy=op_from_model.policy)
    assert op_from_snap == op_from_model

    with pytest.raises(ValueError, match="cannot be combined with inline"):
        pgdm.CreatePolicy(table=Dormitory, policy=decl_pol, name="other")
    with pytest.raises(ValueError, match="cannot be combined with inline"):
        pgdm.CreatePolicy(table=Dormitory, policy=decl_pol, cmd=PolicyCmd.DELETE)
    with pytest.raises(TypeError, match=r"PolicySnapshot or pg\.Policy"):
        pgdm.CreatePolicy(table=Dormitory, policy="bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="requires either"):
        pgdm.CreatePolicy(table=Dormitory)

    # RBAC ops normalize privileges and object_kind to StrEnums
    gs = pgdm.GrantSchema(schema="core", role=APP_ROLE, privileges=("usage",))
    assert gs.privileges == (Privilege.USAGE,)
    gt = pgdm.GrantTable(table=Room, role=APP_ROLE, privileges=[Privilege.SELECT, "insert"])
    assert gt.privileges == (Privilege.SELECT, Privilege.INSERT)
    adp = pgdm.AlterDefaultPrivileges(
        schema="core", role=APP_ROLE, object_kind="tables", privileges=("select",)
    )
    assert adp.object_kind is DefaultPrivilegeObject.TABLES
    assert adp.privileges == (Privilege.SELECT,)
    with pytest.raises(ValueError, match="Invalid schema privilege"):
        pgdm.GrantSchema(schema="core", role=APP_ROLE, privileges=("NO_SUCH_PRIV",))

    # MigrationApp.policy validation and per-call override merging
    base_policy = pgdm.MigrationPolicy(
        online=False,
        ignore_tables=frozenset({"legacy"}),
        lock_policy=pgdm.LockPolicy(lock_timeout="3s"),
    )
    app = pgdm.MigrationApp(pgd.Registry(Region), policy=base_policy)
    assert app.policy.schemas == ("core",)
    assert app.policy.online is False
    assert app.policy.ignore_tables == frozenset({"legacy"})
    assert app.policy.lock_policy.lock_timeout == "3s"
    assert app.online is False
    assert app.ignore_tables == frozenset({"legacy"})
    assert app.lock_policy.lock_timeout == "3s"

    override = pgdm.MigrationPolicy(allow_drift=True, online=True)
    eff = app._effective_policy(override)
    assert eff.allow_drift is True
    assert eff.online is True
    assert eff.schemas == ("core",)
    assert eff.ignore_tables == frozenset({"legacy"})

    with pytest.raises(TypeError, match="must be a MigrationPolicy"):
        pgdm.MigrationApp(
            pgd.Registry(Region),
            policy="bad",  # ty: ignore[invalid-argument-type]
        )


def test_migration_target_and_execution_dataclasses() -> None:
    reg = pgd.Registry(Region, Dormitory)
    from_seq = resolve_target((Region,), schema="core", ignore_tables=frozenset({"legacy"}))
    assert from_seq.tables == (Region,)
    assert from_seq.schema == "core"
    assert from_seq.ignore_tables == frozenset({"legacy"})

    base_target = pgdm.MigrationTarget(
        tables=reg,
        schema="core",
        schemas=("core", "ops"),
        ignore_tables=frozenset({"audit_legacy"}),
    )
    merged = resolve_target(
        base_target,
        schema="custom",
        ignore_tables=frozenset({"temp_import"}),
    )
    assert merged.tables is reg
    assert merged.schema == "custom"
    assert merged.schemas == ("core", "ops")
    assert merged.ignore_tables == frozenset({"audit_legacy", "temp_import"})

    kept = resolve_target(base_target)
    assert kept == base_target

    plan = pgdm.compile_plan((pgdm.CreateSchema(schema="core"),), schema="core")
    step_event = StepRecordEvent(
        migration_record_id=1,
        step_index=0,
        step=plan.steps[0],
        status=MigrationStatusEnum.APPLIED,
        duration_ms=4,
        event_type=MigrationEventTypeEnum.STEP_OK,
    )
    assert step_event.error_detail is None
    scope = ManagedScope(target_schema="core", tables=(Region,))
    exec_spec = PlanExecutionSpec(scope=scope, mode=MigrationModeEnum.VERSIONED)
    assert exec_spec.policy == pgdm.MigrationPolicy()
    assert exec_spec.already_applied_steps == frozenset()

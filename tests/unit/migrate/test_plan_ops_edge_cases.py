"""Unit edge-case tests for migrate/_plan operation constructors, validators, and dependencies."""

import importlib

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate.enums import DefaultPrivilegeObject, PolicyCmd, Privilege
from pgdorm.model import SchemaLintError
from schema import StageGuestFeed
from tests.test_support.rbac_fixtures import Document


def test_op_base_partition_refs_col_owner_and_ident_quoting() -> None:
    op_base = importlib.import_module("pgdorm.migrate._plan._op_base")

    with pytest.raises(KeyError, match="name"):
        op_base.PartitionSpec.from_dict({})

    class _DefaultSqlBounds:
        def to_sql(self, *, expected_strategy: object = None) -> str:
            del expected_strategy
            return "DEFAULT"

    spec = op_base.PartitionSpec.from_bounds(
        "p_default",
        _DefaultSqlBounds(),  # ty: ignore[invalid-argument-type]
    )
    assert spec == op_base.PartitionSpec(name="p_default", is_default=True)

    with pytest.raises(ValueError, match="Table name must be non-empty"):
        op_base.resolve_table_ref("   ")

    from pgdorm.model import TableInfo

    class _EmptyPgTable:
        __pg_meta__ = TableInfo(table="")

    with pytest.raises(TypeError, match=r"Expected a pg\.Table"):
        op_base.resolve_table_ref(_EmptyPgTable)

    with pytest.raises(SchemaLintError, match="does not belong to target table"):
        op_base.resolve_col_ref(StageGuestFeed.email, table_ref="billing.stage_guest_feed")

    with pytest.raises(ValueError, match="Column name must be non-empty"):
        op_base.resolve_col_ref("   ")

    assert op_base.resolve_col_ref(StageGuestFeed.email) == "email"
    assert op_base.format_ident("select") == '"select"'
    assert op_base.format_ident("MixedCase") == '"MixedCase"'


def test_op_validate_escaped_quotes_and_nul_byte() -> None:
    op_val = importlib.import_module("pgdorm.migrate._plan._op_base")
    assert op_val.validate_sql_fragment("note = 'it''s fine'", label="check") == (
        "note = 'it''s fine'"
    )
    with pytest.raises(ValueError, match="NUL byte"):
        op_val.validate_sql_fragment("a = 'bad\x00'", label="check")


def test_column_constraint_and_table_op_validation_and_target_table() -> None:
    alt_gen = pgdm.AlterColumnExpression(table="item", column="total", new_expr="total + tax")
    deps = alt_gen.requires("public", known_cols_by_table={"public.item": {"total", "tax"}})
    assert any(d.kind == "col" and d.name == "tax" for d in deps)
    assert not any(d.kind == "col" and d.name == "total" for d in deps)

    with pytest.raises(ValueError, match="non-empty `new_name`"):
        pgdm.RenameColumn(table="item", old_name="a", new_name="   ")
    assert pgdm.RenameColumn(table="item", old_name="a", new_name="b").target_table == "item"

    with pytest.raises(ValueError, match="at least one column"):
        pgdm.AddPrimaryKey(table="item", name="pk_item", columns=())

    assert pgdm.DropConstraint(table="item", name="ck_a").target_table == "item"

    with pytest.raises(ValueError, match="non-empty schema name"):
        pgdm.CreateSchema(schema="   ")
    with pytest.raises(ValueError, match="non-empty schema name"):
        pgdm.DropSchema(schema="   ")
    with pytest.raises(ValueError, match="non-empty `new_name`"):
        pgdm.RenameTable(old_name="item", new_name="   ")


def test_data_extension_index_and_maint_op_edge_cases() -> None:
    sync_op = pgdm.SyncTypeTable(
        table="status_type",
        pk_column="status_type_id",
        pk_pg_type="integer",
        seeds=((1, "OPEN"), (2, "CLOSED")),
    )
    catalog_mod = importlib.import_module("pgdorm.migrate._catalog")
    steps = sync_op.compile_steps("public")
    assert len(steps) == 1
    assert isinstance(steps[0].action, catalog_mod.QueryAction)
    assert "UNNEST" in steps[0].action.query.sql

    async def _noop(tx: object) -> None:
        del tx

    with pytest.raises(ValueError, match="non-empty `name`"):
        pgdm.RunPython(name="  ", fn=_noop)
    with pytest.raises(TypeError, match="must be callable"):
        pgdm.RunPython(name="bad", fn="not_callable")  # ty: ignore[invalid-argument-type]

    rp_tbl = pgdm.RunPython(name="bf", fn=_noop, target_table="item")
    assert rp_tbl.provides("public") == frozenset()
    assert any(
        d.kind == "table" and d.table == "item"
        for d in rp_tbl.requires("public", known_cols_by_table={})
    )
    assert (
        pgdm.RunPython(name="bf2", fn=_noop).requires("public", known_cols_by_table={})
        == frozenset()
    )

    with pytest.raises(ValueError, match="non-empty extension name"):
        pgdm.CreateExtension(name="   ")
    assert pgdm.CreateExtension(name="pg_trgm", schema="").schema == "public"

    ops_index = importlib.import_module("pgdorm.migrate._plan._ops_index")
    with pytest.raises(TypeError, match="Unsupported index key expression"):
        ops_index._coerce_index_item("item", object())

    reix = pgdm.ReindexIndex(name="ix_item")
    assert reix.provides("public") == frozenset()
    assert reix.requires("public", known_cols_by_table={}) == frozenset()

    cp = pgdm.CreatePartitions(
        table="events",
        partitions=(("events_2025", "FROM ('2025-01-01') TO ('2026-01-01')"),),
    )
    assert cp.partitions[0].for_values == "FROM ('2025-01-01') TO ('2026-01-01')"


def test_policy_rbac_and_trigger_op_edge_cases() -> None:
    with pytest.raises(TypeError, match=r"requires a typed pg\.Expr or None"):
        pgdm.CreatePolicy(table="item", name="p_bad", using=123)  # ty: ignore[invalid-argument-type]

    pol_ins = pgd.Policy("p_ins", cmd=PolicyCmd.INSERT, with_check=pgd.lit(True))
    op_ins = pgdm.CreatePolicy(table=Document, policy=pol_ins)
    assert op_ins.policy.using_sql is None
    assert op_ins.policy.with_check_sql is not None

    pol_all = pgd.Policy("p_all", cmd=PolicyCmd.ALL, using=pgd.lit(True), with_check=pgd.lit(True))
    op_all = pgdm.CreatePolicy(table=Document, policy=pol_all)
    assert op_all.policy.using_sql is not None
    assert op_all.policy.with_check_sql is not None

    with pytest.raises(ValueError, match="grantee cannot be the pseudo-role PUBLIC"):
        pgdm.GrantRole(role="app_role", grantee="PUBLIC")
    with pytest.raises(ValueError, match="grantee cannot be the pseudo-role PUBLIC"):
        pgdm.RevokeRole(role="app_role", grantee="PUBLIC")

    adp = pgdm.AlterDefaultPrivileges(
        schema="public",
        role="PUBLIC",
        object_kind=DefaultPrivilegeObject.TABLES,
        privileges=(Privilege.SELECT,),
    )
    assert not any(d.kind == "role" for d in adp.requires("public", known_cols_by_table={}))

    gt = pgdm.GrantTable(table="item", role="PUBLIC", privileges=(Privilege.SELECT,))
    assert gt.target_table == "item"
    assert gt._table_str() == "item"
    assert not any(d.kind == "role" for d in gt.requires("public", known_cols_by_table={}))

    rt = pgdm.RevokeTable(table="item", role="PUBLIC", privileges=(Privilege.SELECT,))
    assert rt.target_table == "item"
    assert rt._table_str() == "item"

    gsq = pgdm.GrantSchemaSequences(schema="public", role="PUBLIC", privileges=(Privilege.USAGE,))
    assert not any(d.kind == "role" for d in gsq.requires("public", known_cols_by_table={}))

    rsq = pgdm.RevokeSchemaSequences(schema="public", role="PUBLIC", privileges=(Privilege.USAGE,))
    assert not any(d.kind == "role" for d in rsq.requires("public", known_cols_by_table={}))

    sao_on = pgdm.SetAppendOnly(table="item", enabled=True)
    assert sao_on.hazards() == ()
    assert len(sao_on.compile_steps("public")) == 3

    sao_off = pgdm.SetAppendOnly(table="item", enabled=False)
    assert len(sao_off.compile_steps("public")) == 2

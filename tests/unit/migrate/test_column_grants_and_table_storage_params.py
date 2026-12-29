"""Unit tests for column-level Grant.table privileges and table storage parameters."""

import importlib

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgm
from pgdorm.enums import Privilege
from pgdorm.migrate._catalog import (
    CreateIndexDdlSpec,
    DdlAction,
    GrantSnapshot,
    IndexSnapshot,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate.enums import GrantTargetKind
from pgdorm.model import (
    ResolvedIndex,
    TableIrSpec,
    validate_storage_param_value,
)
from pgdorm.query._internal import CompiledDdl
from tests.test_support.dorm import Guest, Room

_from_pg_obj = importlib.import_module("pgdorm.migrate._catalog._from_pg_objects")
_from_pg_parse = importlib.import_module("pgdorm.migrate._catalog._from_pg_parse")

pytestmark = pytest.mark.unit


def test_column_level_grant_model_ddl_diff_replay_and_introspect() -> None:
    g = pgd.Grant.table(
        Guest,
        privileges=(Privilege.SELECT, Privilege.UPDATE),
        columns=(Guest.first_name, Guest.guest_id),
    )
    assert g.columns == ("first_name", "guest_id")

    # Rejects non-column-grantable privileges, wrong-table columns, system columns, bad types
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid table privilege"):
        pgd.Grant.table(Guest, privileges=(Privilege.DELETE,), columns=(Guest.first_name,))
    with pytest.raises(pgd.errors.SchemaLintError, match="does not belong"):
        pgd.Grant.table(Guest, privileges=(Privilege.SELECT,), columns=(Room.number,))
    with pytest.raises(pgd.errors.SchemaLintError, match="system column"):
        pgd.Grant.table(Guest, privileges=(Privilege.SELECT,), columns=(pgd.xmin(Guest),))
    with pytest.raises(TypeError, match="sequence of Col"):
        pgd.Grant.table(
            Guest,
            privileges=(Privilege.SELECT,),
            columns=Guest.first_name,  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(TypeError, match="Col descriptors"):
        pgd.Grant.table(
            Guest,
            privileges=(Privilege.SELECT,),
            columns=("first_name",),  # ty: ignore[invalid-argument-type]
        )
    _col_mod = importlib.import_module("pgdorm.model._fields._col")
    _types_mod = importlib.import_module("pgdorm.model._expr._types")
    fake_col = pgd.Col(
        name="ghost_col",
        resolved=_types_mod.resolve_pg_type(str),
        owner=Guest,
        spec=_col_mod._FieldSpec(),
    )
    with pytest.raises(pgd.errors.SchemaLintError, match="unknown column"):
        pgd.Grant.table(Guest, privileges=(Privilege.SELECT,), columns=(fake_col,))
    assert pgd.Grant.table(
        Guest, privileges=(Privilege.SELECT,), columns=(Guest.first_name, Guest.first_name)
    ).columns == ("first_name",)
    with pytest.raises(pgd.errors.SchemaLintError, match="cannot specify `columns=`"):
        pgd.Grant(kind="schema", schema_name="desk", columns=("first_name",))
    with pytest.raises(TypeError, match="sequence of column"):
        pgm.GrantTable(
            table="desk.guest",
            role="dorm_auditor",
            privileges=(Privilege.SELECT,),
            columns="first_name",
        )
    with pytest.raises(ValueError, match="non-empty"):
        pgm.GrantTable(
            table="desk.guest",
            role="dorm_auditor",
            privileges=(Privilege.SELECT,),
            columns=("  ",),
        )
    assert pgm.GrantTable(
        table="desk.guest",
        role="dorm_auditor",
        privileges=(Privilege.SELECT,),
        columns=("first_name", "first_name"),
    ).columns == ("first_name",)
    with pytest.raises(ValueError, match="only valid on TABLE"):
        CompiledDdl.grant(("SELECT",), "SCHEMA", "desk", "dorm_auditor", columns=("first_name",))
    with pytest.raises(ValueError, match="invalid column privilege"):
        CompiledDdl.grant_table(
            "desk", "guest", "dorm_auditor", ("DELETE",), columns=("first_name",)
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="set_params or reset_params"):
        CompiledDdl.alter_table_storage_params("desk", "guest")

    # Non-current_setting FuncNode in policy & expression ON CONFLICT coverage probe skip
    pol_other = pgd.model.to_policy_sql((Guest.first_name == pgd.func.lower("x")).node)
    assert "lower('x')" in pol_other
    ins_expr_oc = (
        pgd.insert(Guest)
        .values(Guest(email="x@y.z", first_name="X", last_name="Y"))
        .on_conflict_do_nothing(pgd.func.lower(Guest.email))
    )
    _cov_ext = importlib.import_module("pgdorm.query._compile._coverage_extract")
    _cov_ext.inspect_compiled_coverage(pgd.compile(ins_expr_oc), None)

    # DDL compilation
    ddl_grant = CompiledDdl.grant_table(
        "desk", "guest", "dorm_auditor", ("SELECT", "UPDATE"), columns=("first_name", "guest_id")
    )
    assert ddl_grant.sql == (
        "GRANT SELECT (first_name, guest_id), UPDATE (first_name, guest_id) "
        "ON TABLE desk.guest TO dorm_auditor"
    )
    ddl_revoke = CompiledDdl.revoke_table(
        "desk", "guest", "dorm_auditor", ("UPDATE",), columns=("first_name", "guest_id")
    )
    assert ddl_revoke.sql == (
        "REVOKE UPDATE (first_name, guest_id) ON TABLE desk.guest FROM dorm_auditor"
    )

    # GrantSnapshot serialization & canonical hash differentiation
    gs_col = GrantSnapshot(
        role="dorm_auditor",
        target_kind=GrantTargetKind.TABLE,
        schema="desk",
        table="guest",
        columns=("guest_id", "first_name"),
        privileges=(Privilege.SELECT,),
    )
    assert gs_col.columns == ("first_name", "guest_id")
    assert GrantSnapshot.from_dict(gs_col.to_dict()) == gs_col

    # Diff & offline replay roundtrip
    s_empty = SchemaSnapshot(schema="desk", schemas=("desk",), tables={})
    s_with = SchemaSnapshot(schema="desk", schemas=("desk",), tables={}, grants=(gs_col,))
    ops = pgm.diff_snapshots(s_empty, s_with)
    assert any(
        isinstance(op, pgm.GrantTable) and op.columns == ("first_name", "guest_id") for op in ops
    )
    replayed = pgm.replay_migrations_to_snapshot(
        [pgm.Migration(version="0001", title="col_grant", ops=tuple(ops))],
        schema="desk",
        base_snapshot=s_empty,
    )
    assert replayed.canonical_hash() == s_with.canonical_hash()
    rendered_col = pgm.render_python_migration(
        pgm.MigrationPlan(version="0001", title="col_grant", ops=tuple(ops))
    )
    assert 'columns=("first_name", "guest_id")' in rendered_col

    # RenameColumn & DropColumn keep column-level grants consistent during offline replay
    t_guest = TableSnapshot(
        name="guest",
        schema="desk",
        columns=(
            pgm.ColumnSnapshot(name="guest_id", pg_type="bigint", nullable=False),
            pgm.ColumnSnapshot(name="first_name", pg_type="text", nullable=False),
        ),
    )
    s_with_tbl = SchemaSnapshot(
        schema="desk", schemas=("desk",), tables={"guest": t_guest}, grants=(gs_col,)
    )
    replayed_ren = pgm.replay_migrations_to_snapshot(
        [
            pgm.Migration(
                version="0001",
                title="ren_drop",
                ops=(
                    pgm.RenameColumn(table="desk.guest", old_name="first_name", new_name="given"),
                    pgm.DropColumn(table="desk.guest", column="given"),
                ),
            )
        ],
        schema="desk",
        base_snapshot=s_with_tbl,
    )
    assert replayed_ren.grants[0].columns == ("guest_id",)
    replayed_drop_last = pgm.replay_migrations_to_snapshot(
        [
            pgm.Migration(
                version="0002",
                title="drop_last",
                ops=(pgm.DropColumn(table="desk.guest", column="guest_id"),),
            )
        ],
        schema="desk",
        base_snapshot=replayed_ren,
    )
    assert replayed_drop_last.grants == ()

    # Revoke diff + replay
    rev_ops = pgm.diff_snapshots(s_with, s_empty)
    assert any(
        isinstance(op, pgm.RevokeTable) and op.columns == ("first_name", "guest_id")
        for op in rev_ops
    )
    replayed_empty = pgm.replay_migrations_to_snapshot(
        [pgm.Migration(version="0002", title="revoke_col", ops=tuple(rev_ops))],
        schema="desk",
        base_snapshot=s_with,
    )
    assert replayed_empty.canonical_hash() == s_empty.canonical_hash()

    # Column ACL introspection parser
    parsed_roles, parsed_grants = _from_pg_obj._parse_roles_and_grants_rows(
        [
            [("dorm_auditor",)],
            [],
            [],
            [],
            [
                ("desk", "guest", "guest_id", ["dorm_auditor=r/postgres", "other_role=r/postgres"]),
                ("desk", "guest", "first_name", ["dorm_auditor=r/postgres"]),
                ("desk", "other_table", "id", ["dorm_auditor=r/postgres"]),
            ],
            [],
        ],
        target_rels=[("desk", "guest")],
        tracked_roles=frozenset({"dorm_auditor"}),
    )
    assert len(parsed_roles) == 1
    assert parsed_grants == (gs_col,)


def test_table_storage_params_ddl_diff_replay_and_validation() -> None:
    # Snapshot roundtrip & CREATE TABLE WITH (...)
    t1 = TableSnapshot(
        name="queue_job",
        schema="desk",
        storage_params=(("fillfactor", "70"), ("autovacuum_vacuum_scale_factor", "0.01")),
    )
    assert t1.storage_params == (("autovacuum_vacuum_scale_factor", "0.01"), ("fillfactor", "70"))
    assert TableSnapshot.from_dict(t1.to_dict()) == t1

    op_create = pgm.CreateTable(table=t1)
    steps = op_create.compile_steps("desk")
    assert isinstance(steps[0].action, DdlAction)
    assert (
        "WITH (autovacuum_vacuum_scale_factor = 0.01, fillfactor = 70)" in steps[0].action.ddl.sql
    )

    # AlterTableStorageParams DDL, diff, and replay
    t2 = TableSnapshot(
        name="queue_job",
        schema="desk",
        storage_params=(("fillfactor", "80"), ("autovacuum_enabled", "true")),
    )
    s1 = SchemaSnapshot(schema="desk", schemas=("desk",), tables={"queue_job": t1})
    s2 = SchemaSnapshot(schema="desk", schemas=("desk",), tables={"queue_job": t2})
    ops = pgm.diff_snapshots(s1, s2)
    assert len(ops) == 1
    alter_op = ops[0]
    assert isinstance(alter_op, pgm.AlterTableStorageParams)
    assert alter_op.set_params == (("autovacuum_enabled", "true"), ("fillfactor", "80"))
    assert alter_op.reset_params == ("autovacuum_vacuum_scale_factor",)
    alter_step = alter_op.compile_steps("desk")[0].action
    assert isinstance(alter_step, DdlAction)
    alter_sql = alter_step.ddl.sql
    assert "ALTER TABLE desk.queue_job" in alter_sql
    assert "SET (autovacuum_enabled = true, fillfactor = 80)" in alter_sql
    assert "RESET (autovacuum_vacuum_scale_factor)" in alter_sql
    rendered_sp = pgm.render_python_migration(
        pgm.MigrationPlan(version="0001", title="alter_sp", ops=tuple(ops))
    )
    assert "AlterTableStorageParams(" in rendered_sp

    replayed = pgm.replay_migrations_to_snapshot(
        [pgm.Migration(version="0001", title="alter_sp", ops=tuple(ops))],
        schema="desk",
        base_snapshot=s1,
    )
    assert replayed.canonical_hash() == s2.canonical_hash()

    # Live pg_class.reloptions parsing
    live_tbl = _from_pg_parse.build_live_table(
        _from_pg_parse.LiveTableInputs(
            rel=(1, "desk", "queue_job", "r", "p", False, False, False, ["fillfactor=70"]),
            rel_attrs=[],
            rel_cons=[],
            rel_idxs=[],
            part_row=None,
            ad_map={},
        )
    )
    assert live_tbl.storage_params == (("fillfactor", "70"),)

    # Validation guards & AlterTableStorageParams Mapping/protocol helpers
    sp_map = pgm.AlterTableStorageParams(
        table="queue_job", schema="desk", set_params={"fillfactor": 75}
    )
    assert sp_map.target_table == "desk.queue_job"
    assert (
        pgm.AlterTableStorageParams(
            table="desk.queue_job", set_params={"fillfactor": 75}
        ).target_table
        == "desk.queue_job"
    )
    assert sp_map.provides("desk") == frozenset()
    assert sp_map.requires("desk", known_cols_by_table={})
    rendered_only_set = pgm.render_python_migration(
        pgm.MigrationPlan(version="0002", title="sp_set_only", ops=(sp_map,))
    )
    assert "reset_params" not in rendered_only_set
    with pytest.raises(ValueError, match="set_params or reset_params"):
        pgm.AlterTableStorageParams(table="desk.queue_job")
    with pytest.raises(TypeError, match="expects a Mapping"):

        class _BadWith(pgd.Table, schema="desk", with_="fillfactor=70"):
            bad_with_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.errors.SchemaLintError, match="concrete managed tables"):

        class _RoWith(pgd.Table, schema="desk", read_only=True, with_={"fillfactor": 70}):
            ro_with_id: pgd.Col[int] = pgd.pk()


@pytest.mark.parametrize(
    "valid_val",
    [
        "true",
        "false",
        "off",
        "70",
        "-1",
        "+10",
        "0.01",
        "1e+5",
        "'v1'",
        "'it''s'",
        "''",
    ],
)
def test_validate_storage_param_value_accepts_valid_sql_literals(valid_val: str) -> None:
    assert validate_storage_param_value(valid_val) == valid_val


@pytest.mark.parametrize(
    "bad_val",
    [
        "",
        "a\x00b",
        "70); DROP TABLE desk.guest; --",
        "70; DROP TABLE x",
        "70--comment",
        "--",
        "70/*c*/",
        "'unterminated",
        "'",
        "'ok'); DROP TABLE x; --'",
        "'a'''b'",
        " 70",
        "70\nDROP TABLE x",
    ],
)
def test_validate_storage_param_value_rejects_injection_and_bad_literals(bad_val: str) -> None:
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid storage parameter value"):
        validate_storage_param_value(bad_val)


def test_storage_params_fail_closed_across_ddl_and_migrate_boundaries() -> None:
    inj_val = "70); DROP TABLE desk.guest; --"
    inj_key = "fillfactor); DROP TABLE desk.guest; --"

    with pytest.raises(TypeError, match="must be str"):
        validate_storage_param_value(70)  # ty: ignore[invalid-argument-type]

    # 1. AlterTableStorageParams Sequence branch
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid storage parameter value"):
        pgm.AlterTableStorageParams(table="desk.guest", set_params=[("fillfactor", inj_val)])
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid index storage parameter key"):
        pgm.AlterTableStorageParams(table="desk.guest", set_params=[(inj_key, "70")])
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid index storage parameter key"):
        pgm.AlterTableStorageParams(table="desk.guest", reset_params=(inj_key,))

    # 2. IndexSnapshot, TableSnapshot, CreateIndexDdlSpec
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid storage parameter value"):
        IndexSnapshot(name="ix_a", columns=("id",), storage_params=(("fillfactor", inj_val),))
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid index storage parameter key"):
        IndexSnapshot(name="ix_a", columns=("id",), storage_params=((inj_key, "70"),))
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid storage parameter value"):
        TableSnapshot(name="guest", schema="desk", storage_params=(("fillfactor", inj_val),))
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid index storage parameter key"):
        TableSnapshot(name="guest", schema="desk", storage_params=((inj_key, "70"),))
    valid_spec = CreateIndexDdlSpec(
        schema="desk",
        table="guest",
        name="ix_a",
        columns=("id",),
        storage_params=(("fillfactor", "80"),),
    )
    assert valid_spec.storage_params == (("fillfactor", "80"),)
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid storage parameter value"):
        CreateIndexDdlSpec(
            schema="desk",
            table="guest",
            name="ix_a",
            columns=("id",),
            storage_params=(("fillfactor", inj_val),),
        )
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid index storage parameter key"):
        CreateIndexDdlSpec(
            schema="desk",
            table="guest",
            name="ix_a",
            columns=("id",),
            storage_params=((inj_key, "80"),),
        )

    # 3. CompiledDdl emission boundaries (create_table, create_index, alter_table_storage_params)
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid storage parameter value"):
        CompiledDdl.create_table(
            TableIrSpec(
                schema="desk", name="guest", columns=(), storage_params=(("fillfactor", inj_val),)
            )
        )
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid index storage parameter key"):
        CompiledDdl.create_table(
            TableIrSpec(schema="desk", name="guest", columns=(), storage_params=((inj_key, "70"),))
        )
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid storage parameter value"):
        CompiledDdl.create_index(
            ResolvedIndex(name="ix_a", columns=("id",), storage_params=(("fillfactor", inj_val),)),
            schema="desk",
            table="guest",
        )
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid index storage parameter key"):
        CompiledDdl.create_index(
            ResolvedIndex(name="ix_a", columns=("id",), storage_params=((inj_key, "80"),)),
            schema="desk",
            table="guest",
        )
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid storage parameter value"):
        CompiledDdl.alter_table_storage_params(
            "desk", "guest", set_params=(("fillfactor", inj_val),)
        )
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid index storage parameter key"):
        CompiledDdl.alter_table_storage_params("desk", "guest", set_params=((inj_key, "70"),))
    with pytest.raises(pgd.errors.SchemaLintError, match="Invalid index storage parameter key"):
        CompiledDdl.alter_table_storage_params("desk", "guest", reset_params=(inj_key,))

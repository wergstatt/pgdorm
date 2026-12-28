"""Mutation-hardening contracts for canonical_hash, partition rebuilds, _replay_state, and diff."""

from dataclasses import replace

import pytest

import pgdorm.migrate as pgdm
from pgdorm.enums import (
    DefaultPrivilegeObject,
    IndexMethod,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
)
from pgdorm.migrate.enums import ConstraintKind, GrantTargetKind
from tests.test_support.plan_builders import DEST, SENS, base_tbl, col, hz_tuples, replay_ops

pytestmark = pytest.mark.unit


def _nn(name: str, pg_type: str = "bigint", *, primary_key: bool = False) -> pgdm.ColumnSnapshot:
    return col(name, pg_type, nullable=False, primary_key=primary_key)


def test_canonical_hash_stays_invariant_to_type_seeds_for_mode_b_interop() -> None:
    tbl = base_tbl("status_type", schema="core")
    snap_empty = pgdm.SchemaSnapshot(schema="core", tables={"status_type": tbl})
    snap_seeded = pgdm.SchemaSnapshot(
        schema="core",
        tables={"status_type": replace(tbl, type_seeds=(("1", "open"), ("2", "closed")))},
    )
    assert snap_empty.canonical_hash() == snap_seeded.canonical_hash()


def test_partition_rebuild_preserves_type_seeds_and_drops_readds_sibling_fks() -> None:
    parent_cur = base_tbl("status_type", schema="core", type_seeds=(("1", "open"), ("2", "closed")))
    parent_des = replace(
        parent_cur,
        partition_by=pgdm.PartitionSnapshot(
            strategy=PartitionStrategy.LIST, columns=("status_type_id",)
        ),
    )
    other_tbl = base_tbl("other", schema="core", include_code=False)
    fk_unchanged = pgdm.FkSnapshot(
        name="fk_child_status",
        columns=("status_type_id",),
        ref_schema="core",
        ref_table="status_type",
        ref_columns=("status_type_id",),
    )
    fk_modified_cur = pgdm.FkSnapshot(
        name="fk_child_status_alt",
        columns=("alt_status_id",),
        ref_schema="core",
        ref_table="status_type",
        ref_columns=("status_type_id",),
        on_delete="RESTRICT",
    )
    fk_unrelated = pgdm.FkSnapshot(
        name="fk_child_other",
        columns=("other_id",),
        ref_schema="core",
        ref_table="other",
        ref_columns=("other_id",),
    )
    child_cur = pgdm.TableSnapshot(
        name="child",
        schema="core",
        columns=(
            _nn("child_id", primary_key=True),
            _nn("status_type_id", "integer"),
            _nn("alt_status_id", "integer"),
            _nn("other_id"),
        ),
        primary_key_columns=("child_id",),
        foreign_keys=(fk_unchanged, fk_modified_cur, fk_unrelated),
    )
    child_des = replace(
        child_cur,
        foreign_keys=(fk_unchanged, replace(fk_modified_cur, on_delete="CASCADE"), fk_unrelated),
    )

    cur = pgdm.SchemaSnapshot(
        schema="core", tables={"status_type": parent_cur, "child": child_cur, "other": other_tbl}
    )
    des = pgdm.SchemaSnapshot(
        schema="core", tables={"status_type": parent_des, "child": child_des, "other": other_tbl}
    )
    ops = pgdm.diff_snapshots(cur, des)

    def _idx(pred: object) -> int:
        assert callable(pred)
        return next(i for i, op in enumerate(ops) if pred(op))

    drop_fk_i = _idx(
        lambda op: (
            isinstance(op, pgdm.DropConstraint)
            and op.name == "fk_child_status"
            and op.constraint_kind is ConstraintKind.FK
        )
    )
    drop_tbl_i = _idx(lambda op: isinstance(op, pgdm.DropTable) and op.table == "status_type")
    create_tbl_i = _idx(
        lambda op: isinstance(op, pgdm.CreateTable) and op.table.name == "status_type"
    )
    sync_i = _idx(
        lambda op: (
            isinstance(op, pgdm.SyncTypeTable)
            and op.table == "status_type"
            and op.seeds == (("1", "open"), ("2", "closed"))
        )
    )
    add_fk_i = _idx(
        lambda op: isinstance(op, pgdm.AddForeignKey) and op.fk.name == "fk_child_status"
    )
    assert drop_fk_i < drop_tbl_i < create_tbl_i < add_fk_i
    assert create_tbl_i < sync_i
    assert (
        sum(
            1
            for op in ops
            if isinstance(op, pgdm.DropConstraint) and op.name == "fk_child_status_alt"
        )
        == 1
    )
    assert (
        sum(
            1
            for op in ops
            if isinstance(op, pgdm.AddForeignKey) and op.fk.name == "fk_child_status_alt"
        )
        == 1
    )
    assert not any(
        isinstance(op, pgdm.DropConstraint) and op.name == "fk_child_other" for op in ops
    )


def test_replay_rename_column_preserves_siblings_and_scopes_cross_table_fks() -> None:
    app_item = pgdm.TableSnapshot(
        name="item",
        schema="app",
        columns=(
            _nn("old_key", primary_key=True),
            _nn("keep_col", primary_key=True),
            _nn("old_span", "daterange"),
            _nn("keep_span", "daterange"),
        ),
        primary_key_columns=("old_key", "keep_col"),
        unique_constraints=(pgdm.UniqueSnapshot(name="uq_pair", columns=("old_key", "keep_col")),),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_local",
                columns=("old_key", "keep_col"),
                ref_schema="app",
                ref_table="other",
                ref_columns=("old_key", "keep_col"),
            ),
        ),
        indexes=(
            pgdm.IndexSnapshot(
                name="ix_pair", columns=("old_key", "keep_col"), include=("old_key", "keep_col")
            ),
        ),
        temporal_constraints=(
            pgdm.TemporalSnapshot(
                name="tq_pair",
                columns=("old_key", "keep_col"),
                range_column="old_span",
                is_primary_key=False,
            ),
        ),
        excludes=(
            pgdm.ExcludeSnapshot(
                name="ex_pair",
                using=IndexMethod.GIST,
                elements=(("old_key", "="), ("keep_col", "&&")),
            ),
        ),
        partition_by=pgdm.PartitionSnapshot(
            strategy=PartitionStrategy.RANGE, columns=("old_key", "keep_col")
        ),
    )
    app_other = pgdm.TableSnapshot(
        name="other",
        schema="app",
        columns=(_nn("old_key", primary_key=True), _nn("keep_col", primary_key=True)),
        primary_key_columns=("old_key", "keep_col"),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_same_schema_implicit",
                columns=("old_key", "keep_col"),
                ref_schema=None,
                ref_table="item",
                ref_columns=("old_key", "keep_col"),
            ),
            pgdm.FkSnapshot(
                name="fk_self_other",
                columns=("old_key",),
                ref_schema="app",
                ref_table="other",
                ref_columns=("old_key",),
            ),
        ),
    )
    desk_item = pgdm.TableSnapshot(
        name="item",
        schema="desk",
        columns=(_nn("old_key", primary_key=True),),
        primary_key_columns=("old_key",),
    )
    desk_child = pgdm.TableSnapshot(
        name="child",
        schema="desk",
        columns=(_nn("child_id", primary_key=True), _nn("a_key"), _nn("d_key")),
        primary_key_columns=("child_id",),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_to_app_item",
                columns=("a_key",),
                ref_schema="app",
                ref_table="item",
                ref_columns=("old_key",),
            ),
            pgdm.FkSnapshot(
                name="fk_to_desk_item",
                columns=("d_key",),
                ref_schema=None,
                ref_table="item",
                ref_columns=("old_key",),
            ),
        ),
    )

    replayed = replay_ops(
        (
            pgdm.CreateSchema(schema="app"),
            pgdm.CreateSchema(schema="desk"),
            pgdm.CreateTable(table=app_other),
            pgdm.CreateTable(table=app_item),
            pgdm.CreateTable(table=desk_item),
            pgdm.CreateTable(table=desk_child),
            pgdm.RenameColumn(table="item", schema="app", old_name="old_key", new_name="new_key"),
            pgdm.RenameColumn(table="item", schema="app", old_name="old_span", new_name="new_span"),
        ),
        schema="public",
    )

    t_item = replayed.tables["app.item"]
    assert [c.name for c in t_item.columns] == ["new_key", "keep_col", "new_span", "keep_span"]
    assert t_item.primary_key_columns == ("new_key", "keep_col")
    assert t_item.unique_constraints[0].columns == ("new_key", "keep_col")
    assert t_item.foreign_keys[0].columns == ("new_key", "keep_col")
    assert t_item.indexes[0].columns == ("new_key", "keep_col")
    assert t_item.indexes[0].include == ("new_key", "keep_col")
    assert t_item.temporal_constraints[0].columns == ("new_key", "keep_col")
    assert t_item.temporal_constraints[0].range_column == "new_span"
    assert t_item.excludes[0].elements == (("new_key", "="), ("keep_col", "&&"))
    assert t_item.partition_by is not None
    assert t_item.partition_by.columns == ("new_key", "keep_col")

    other_fks = {fk.name: fk.ref_columns for fk in replayed.tables["app.other"].foreign_keys}
    assert other_fks == {
        "fk_same_schema_implicit": ("new_key", "keep_col"),
        "fk_self_other": ("old_key",),
    }
    desk_fks = {fk.name: fk.ref_columns for fk in replayed.tables["desk.child"].foreign_keys}
    assert desk_fks == {"fk_to_app_item": ("new_key",), "fk_to_desk_item": ("old_key",)}

    plain = pgdm.TableSnapshot(
        name="plain", schema="app", columns=(_nn("old_c", primary_key=True),)
    )
    plain_replayed = replay_ops(
        (
            pgdm.CreateTable(table=plain),
            pgdm.RenameColumn(table="plain", schema="app", old_name="old_c", new_name="new_c"),
        )
    )
    assert plain_replayed.tables["plain"].partition_by is None
    assert [c.name for c in plain_replayed.tables["plain"].columns] == ["new_c"]


def test_replay_drop_table_state_scopes_grants_strictly_to_dropped_table() -> None:
    replayed = replay_ops(
        (
            pgdm.CreateSchema(schema="app"),
            pgdm.CreateSchema(schema="desk"),
            pgdm.CreateTable(
                table=pgdm.TableSnapshot(
                    name="item", schema="app", columns=(_nn("id", primary_key=True),)
                )
            ),
            pgdm.CreateTable(
                table=pgdm.TableSnapshot(
                    name="keep", schema="app", columns=(_nn("id", primary_key=True),)
                )
            ),
            pgdm.CreateTable(
                table=pgdm.TableSnapshot(
                    name="item", schema="desk", columns=(_nn("id", primary_key=True),)
                )
            ),
            pgdm.CreateRole(name="app_rw"),
            pgdm.GrantSchema(schema="app", role="app_rw", privileges=(Privilege.USAGE,)),
            pgdm.GrantSchemaSequences(schema="app", role="app_rw", privileges=(Privilege.USAGE,)),
            pgdm.AlterDefaultPrivileges(
                schema="app",
                role="app_rw",
                object_kind=DefaultPrivilegeObject.TABLES,
                privileges=(Privilege.SELECT,),
            ),
            pgdm.GrantTable(
                table="item", schema="app", role="app_rw", privileges=(Privilege.SELECT,)
            ),
            pgdm.GrantTable(
                table="keep", schema="app", role="app_rw", privileges=(Privilege.SELECT,)
            ),
            pgdm.GrantTable(
                table="item", schema="desk", role="app_rw", privileges=(Privilege.SELECT,)
            ),
            pgdm.DropTable(table="item", schema="app"),
        ),
        schema="public",
    )
    assert set(replayed.tables) == {"app.keep", "desk.item"}
    assert {(g.role, g.target_kind, g.schema, g.table) for g in replayed.grants} == {
        ("app_rw", GrantTargetKind.SCHEMA, "app", None),
        ("app_rw", GrantTargetKind.SEQUENCES, "app", None),
        ("app_rw", GrantTargetKind.DEFAULT_TABLES, "app", None),
        ("app_rw", GrantTargetKind.TABLE, "app", "keep"),
        ("app_rw", GrantTargetKind.TABLE, "desk", "item"),
    }


@pytest.mark.parametrize(
    ("cur_pol", "des_pol", "expect_replace"),
    [
        pytest.param(
            pgdm.PolicySnapshot(name="p", cmd=PolicyCmd.SELECT, roles=(), using_sql="true"),
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("PUBLIC",), using_sql="true"
            ),
            False,
            id="empty-roles-equals-public",
        ),
        pytest.param(
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("public",), using_sql="true"
            ),
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("PUBLIC",), using_sql="true"
            ),
            False,
            id="lowercase-public-equals-public",
        ),
        pytest.param(
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("app_rw", "public"), using_sql="true"
            ),
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("PUBLIC",), using_sql="true"
            ),
            False,
            id="public-absorbs-named-role",
        ),
        pytest.param(
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("app_rw", "app_ro"), using_sql="true"
            ),
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("app_ro", "app_rw"), using_sql="true"
            ),
            False,
            id="role-order-normalized",
        ),
        pytest.param(
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("app_rw",), using_sql="true"
            ),
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("PUBLIC",), using_sql="true"
            ),
            True,
            id="named-role-vs-public-replaces",
        ),
        pytest.param(
            pgdm.PolicySnapshot(name="p", permissive=True, cmd=PolicyCmd.SELECT, using_sql="true"),
            pgdm.PolicySnapshot(name="p", permissive=False, cmd=PolicyCmd.SELECT, using_sql="true"),
            True,
            id="permissive-flip-replaces",
        ),
        pytest.param(
            pgdm.PolicySnapshot(name="p", cmd=PolicyCmd.SELECT, using_sql="true"),
            pgdm.PolicySnapshot(name="p", cmd=PolicyCmd.DELETE, using_sql="true"),
            True,
            id="cmd-change-replaces",
        ),
        pytest.param(
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.UPDATE, using_sql="true", with_check_sql="id > 0"
            ),
            pgdm.PolicySnapshot(
                name="p", cmd=PolicyCmd.UPDATE, using_sql="true", with_check_sql="id > 1"
            ),
            True,
            id="with-check-change-replaces",
        ),
    ],
)
def test_policy_signature_normalization_matrix(
    cur_pol: pgdm.PolicySnapshot, des_pol: pgdm.PolicySnapshot, expect_replace: bool
) -> None:
    base = pgdm.TableSnapshot(
        name="item", schema="app", columns=(_nn("id", primary_key=True),), rls_enabled=True
    )
    cur = pgdm.SchemaSnapshot(schema="app", tables={"item": replace(base, policies=(cur_pol,))})
    des = pgdm.SchemaSnapshot(schema="app", tables={"item": replace(base, policies=(des_pol,))})
    ops = pgdm.diff_snapshots(cur, des)
    assert (
        ([op.op_kind for op in ops] == ["drop_policy", "create_policy"])
        if expect_replace
        else (ops == ())
    )


@pytest.mark.parametrize(
    ("old_type", "new_type", "is_safe"),
    [
        pytest.param("numeric(10,2)", "numeric", True, id="numeric-to-unbounded"),
        pytest.param("numeric(10,2)", "numeric(10,2)", True, id="numeric-same"),
        pytest.param("numeric(10,2)", "numeric(14,2)", True, id="numeric-wider-same-scale"),
        pytest.param("numeric(10)", "numeric(12,0)", True, id="numeric-default-scale-zero"),
        pytest.param("numeric(10,2)", "numeric(14,3)", False, id="numeric-different-scale"),
        pytest.param("numeric(10,2)", "numeric(8,2)", False, id="numeric-narrower-precision"),
        pytest.param("numeric", "numeric(10,2)", False, id="numeric-unbounded-to-bounded"),
        pytest.param("numeric(10,2)", "bigint", False, id="numeric-to-bigint"),
        pytest.param("varchar(10)", "varchar(10)", True, id="varchar-equal"),
        pytest.param("varchar(10)", "varchar(20)", True, id="varchar-wider"),
        pytest.param("varchar(10)", "text", True, id="varchar-n-to-text"),
        pytest.param("character varying", "text", True, id="varchar-unbounded-to-text"),
        pytest.param("text", "varchar(10)", False, id="text-to-varchar"),
        pytest.param(None, "text", False, id="unknown-old-type"),
    ],
)
def test_numeric_and_varchar_type_widening_matrix(
    old_type: str | None, new_type: str, is_safe: bool
) -> None:
    op = pgdm.AlterColumnType(table="app.item", column="val", old_type=old_type, new_type=new_type)
    st = pgdm.compile_plan((op,), schema="app").steps[0]
    if is_safe:
        assert hz_tuples(op) == ()
        assert st.hazard_level is SENS
    else:
        assert hz_tuples(op) == ((DEST, "alter_column_type_rewrite", "app.item"),)
        assert st.hazard_level is DEST

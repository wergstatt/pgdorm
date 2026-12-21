"""Mutation-hardening contracts for canonical_hash, partition rebuilds, _replay_state, and diff."""

from dataclasses import replace

import pytest

import pgdorm.migrate as pgm
from pgdorm.enums import (
    DefaultPrivilegeObject,
    IndexMethod,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
)
from pgdorm.migrate.enums import ConstraintKind, GrantTargetKind

pytestmark = pytest.mark.unit


def _col(
    name: str,
    pg_type: str = "bigint",
    *,
    nullable: bool = False,
    primary_key: bool = False,
) -> pgm.ColumnSnapshot:
    return pgm.ColumnSnapshot(
        name=name, pg_type=pg_type, nullable=nullable, primary_key=primary_key
    )


def test_canonical_hash_stays_invariant_to_type_seeds_for_mode_b_interop() -> None:
    # Mode B `upgrade_schema` introspects without Python `TypeTable` classes (`type_seeds=()`),
    # whereas Mode A `sync_schema` populates `type_seeds`. Keeping `canonical_hash()` structural
    # prevents false-positive `snapshot_hash_mismatch` across Mode A <-> Mode B transitions;
    # wiped TypeTable rows are caught separately by `_wiped_type_table_items` and `detect_drift`.
    base_tbl = pgm.TableSnapshot(
        name="status_type",
        schema="core",
        columns=(_col("status_type_id", "integer", primary_key=True), _col("code", "text")),
        primary_key_columns=("status_type_id",),
    )
    snap_empty = pgm.SchemaSnapshot(schema="core", tables={"status_type": base_tbl})
    snap_seeded = pgm.SchemaSnapshot(
        schema="core",
        tables={"status_type": replace(base_tbl, type_seeds=(("1", "open"), ("2", "closed")))},
    )
    assert snap_empty.canonical_hash() == snap_seeded.canonical_hash()


def test_partition_rebuild_preserves_type_seeds_and_drops_readds_sibling_fks() -> None:
    parent_cur = pgm.TableSnapshot(
        name="status_type",
        schema="core",
        columns=(_col("status_type_id", "integer", primary_key=True), _col("code", "text")),
        primary_key_columns=("status_type_id",),
        type_seeds=(("1", "open"), ("2", "closed")),
    )
    parent_des = replace(
        parent_cur,
        partition_by=pgm.PartitionSnapshot(
            strategy=PartitionStrategy.LIST, columns=("status_type_id",)
        ),
    )
    other_tbl = pgm.TableSnapshot(
        name="other",
        schema="core",
        columns=(_col("other_id", primary_key=True),),
        primary_key_columns=("other_id",),
    )
    fk_unchanged = pgm.FkSnapshot(
        name="fk_child_status",
        columns=("status_type_id",),
        ref_schema="core",
        ref_table="status_type",
        ref_columns=("status_type_id",),
    )
    fk_modified_cur = pgm.FkSnapshot(
        name="fk_child_status_alt",
        columns=("alt_status_id",),
        ref_schema="core",
        ref_table="status_type",
        ref_columns=("status_type_id",),
        on_delete="RESTRICT",
    )
    fk_modified_des = replace(fk_modified_cur, on_delete="CASCADE")
    fk_unrelated = pgm.FkSnapshot(
        name="fk_child_other",
        columns=("other_id",),
        ref_schema="core",
        ref_table="other",
        ref_columns=("other_id",),
    )
    child_cur = pgm.TableSnapshot(
        name="child",
        schema="core",
        columns=(
            _col("child_id", primary_key=True),
            _col("status_type_id", "integer"),
            _col("alt_status_id", "integer"),
            _col("other_id"),
        ),
        primary_key_columns=("child_id",),
        foreign_keys=(fk_unchanged, fk_modified_cur, fk_unrelated),
    )
    child_des = replace(child_cur, foreign_keys=(fk_unchanged, fk_modified_des, fk_unrelated))

    cur = pgm.SchemaSnapshot(
        schema="core",
        tables={"status_type": parent_cur, "child": child_cur, "other": other_tbl},
    )
    des = pgm.SchemaSnapshot(
        schema="core",
        tables={"status_type": parent_des, "child": child_des, "other": other_tbl},
    )
    ops = pgm.diff_snapshots(cur, des)

    drop_fk_i = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.DropConstraint)
        and op.table == "child"
        and op.name == "fk_child_status"
        and op.constraint_kind is ConstraintKind.FK
    )
    drop_tbl_i = next(
        i for i, op in enumerate(ops) if isinstance(op, pgm.DropTable) and op.table == "status_type"
    )
    create_tbl_i = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.CreateTable) and op.table.name == "status_type"
    )
    sync_i = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.SyncTypeTable)
        and op.table == "status_type"
        and op.seeds == (("1", "open"), ("2", "closed"))
    )
    add_fk_i = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.AddForeignKey)
        and op.table == "child"
        and op.fk.name == "fk_child_status"
    )
    assert drop_fk_i < drop_tbl_i < create_tbl_i < add_fk_i
    assert create_tbl_i < sync_i
    # Modified FK is dropped/re-added once (no duplicate DropConstraint/AddForeignKey)
    assert (
        sum(
            1
            for op in ops
            if isinstance(op, pgm.DropConstraint) and op.name == "fk_child_status_alt"
        )
        == 1
    )
    assert (
        sum(
            1
            for op in ops
            if isinstance(op, pgm.AddForeignKey) and op.fk.name == "fk_child_status_alt"
        )
        == 1
    )
    # Unrelated FK is untouched
    assert not any(isinstance(op, pgm.DropConstraint) and op.name == "fk_child_other" for op in ops)


def test_replay_rename_column_preserves_siblings_and_scopes_cross_table_fks() -> None:
    app_item = pgm.TableSnapshot(
        name="item",
        schema="app",
        columns=(
            _col("old_key", primary_key=True),
            _col("keep_col", primary_key=True),
            _col("old_span", "daterange"),
            _col("keep_span", "daterange"),
        ),
        primary_key_columns=("old_key", "keep_col"),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_pair", columns=("old_key", "keep_col")),),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_local",
                columns=("old_key", "keep_col"),
                ref_schema="app",
                ref_table="other",
                ref_columns=("old_key", "keep_col"),
            ),
        ),
        indexes=(
            pgm.IndexSnapshot(
                name="ix_pair",
                columns=("old_key", "keep_col"),
                include=("old_key", "keep_col"),
            ),
        ),
        temporal_constraints=(
            pgm.TemporalSnapshot(
                name="tq_pair",
                columns=("old_key", "keep_col"),
                range_column="old_span",
                is_primary_key=False,
            ),
        ),
        excludes=(
            pgm.ExcludeSnapshot(
                name="ex_pair",
                using=IndexMethod.GIST,
                elements=(("old_key", "="), ("keep_col", "&&")),
            ),
        ),
        partition_by=pgm.PartitionSnapshot(
            strategy=PartitionStrategy.RANGE, columns=("old_key", "keep_col")
        ),
    )
    app_other = pgm.TableSnapshot(
        name="other",
        schema="app",
        columns=(_col("old_key", primary_key=True), _col("keep_col", primary_key=True)),
        primary_key_columns=("old_key", "keep_col"),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_same_schema_implicit",
                columns=("old_key", "keep_col"),
                ref_schema=None,
                ref_table="item",
                ref_columns=("old_key", "keep_col"),
            ),
            pgm.FkSnapshot(
                name="fk_self_other",
                columns=("old_key",),
                ref_schema="app",
                ref_table="other",
                ref_columns=("old_key",),
            ),
        ),
    )
    desk_item = pgm.TableSnapshot(
        name="item",
        schema="desk",
        columns=(_col("old_key", primary_key=True),),
        primary_key_columns=("old_key",),
    )
    desk_child = pgm.TableSnapshot(
        name="child",
        schema="desk",
        columns=(_col("child_id", primary_key=True), _col("a_key"), _col("d_key")),
        primary_key_columns=("child_id",),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_to_app_item",
                columns=("a_key",),
                ref_schema="app",
                ref_table="item",
                ref_columns=("old_key",),
            ),
            pgm.FkSnapshot(
                name="fk_to_desk_item",
                columns=("d_key",),
                ref_schema=None,
                ref_table="item",
                ref_columns=("old_key",),
            ),
        ),
    )

    replayed = pgm.replay_migrations_to_snapshot(
        (
            pgm.Migration(
                version="20261201_000001",
                title="rename_col_matrix",
                ops=(
                    pgm.CreateSchema(schema="app"),
                    pgm.CreateSchema(schema="desk"),
                    pgm.CreateTable(table=app_other),
                    pgm.CreateTable(table=app_item),
                    pgm.CreateTable(table=desk_item),
                    pgm.CreateTable(table=desk_child),
                    pgm.RenameColumn(
                        table="item", schema="app", old_name="old_key", new_name="new_key"
                    ),
                    pgm.RenameColumn(
                        table="item", schema="app", old_name="old_span", new_name="new_span"
                    ),
                ),
            ),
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

    # Cross-table FKs targeting app.item update; FKs targeting app.other or desk.item stay intact
    other_fks = {fk.name: fk.ref_columns for fk in replayed.tables["app.other"].foreign_keys}
    assert other_fks["fk_same_schema_implicit"] == ("new_key", "keep_col")
    assert other_fks["fk_self_other"] == ("old_key",)

    desk_fks = {fk.name: fk.ref_columns for fk in replayed.tables["desk.child"].foreign_keys}
    assert desk_fks["fk_to_app_item"] == ("new_key",)
    assert desk_fks["fk_to_desk_item"] == ("old_key",)

    # Non-partitioned table stays partition_by=None after RenameColumn
    plain = pgm.TableSnapshot(
        name="plain", schema="app", columns=(_col("old_c", primary_key=True),)
    )
    plain_replayed = pgm.replay_migrations_to_snapshot(
        (
            pgm.Migration(
                version="20261201_000002",
                title="rename_plain",
                ops=(
                    pgm.CreateTable(table=plain),
                    pgm.RenameColumn(
                        table="plain", schema="app", old_name="old_c", new_name="new_c"
                    ),
                ),
            ),
        ),
        schema="app",
    )
    assert plain_replayed.tables["plain"].partition_by is None
    assert [c.name for c in plain_replayed.tables["plain"].columns] == ["new_c"]


def test_replay_drop_table_state_scopes_grants_strictly_to_dropped_table() -> None:
    app_item = pgm.TableSnapshot(name="item", schema="app", columns=(_col("id", primary_key=True),))
    app_keep = pgm.TableSnapshot(name="keep", schema="app", columns=(_col("id", primary_key=True),))
    desk_item = pgm.TableSnapshot(
        name="item", schema="desk", columns=(_col("id", primary_key=True),)
    )
    replayed = pgm.replay_migrations_to_snapshot(
        (
            pgm.Migration(
                version="20261201_000001",
                title="drop_scoped",
                ops=(
                    pgm.CreateSchema(schema="app"),
                    pgm.CreateSchema(schema="desk"),
                    pgm.CreateTable(table=app_item),
                    pgm.CreateTable(table=app_keep),
                    pgm.CreateTable(table=desk_item),
                    pgm.CreateRole(name="app_rw"),
                    pgm.GrantSchema(schema="app", role="app_rw", privileges=(Privilege.USAGE,)),
                    pgm.GrantSchemaSequences(
                        schema="app", role="app_rw", privileges=(Privilege.USAGE,)
                    ),
                    pgm.AlterDefaultPrivileges(
                        schema="app",
                        role="app_rw",
                        object_kind=DefaultPrivilegeObject.TABLES,
                        privileges=(Privilege.SELECT,),
                    ),
                    pgm.GrantTable(
                        table="item", schema="app", role="app_rw", privileges=(Privilege.SELECT,)
                    ),
                    pgm.GrantTable(
                        table="keep", schema="app", role="app_rw", privileges=(Privilege.SELECT,)
                    ),
                    pgm.GrantTable(
                        table="item", schema="desk", role="app_rw", privileges=(Privilege.SELECT,)
                    ),
                    pgm.DropTable(table="item", schema="app"),
                ),
            ),
        ),
        schema="public",
    )
    assert set(replayed.tables) == {"app.keep", "desk.item"}
    grant_keys = {(g.role, g.target_kind, g.schema, g.table) for g in replayed.grants}
    assert ("app_rw", GrantTargetKind.TABLE, "app", "item") not in grant_keys
    assert {
        ("app_rw", GrantTargetKind.SCHEMA, "app", None),
        ("app_rw", GrantTargetKind.SEQUENCES, "app", None),
        ("app_rw", GrantTargetKind.DEFAULT_TABLES, "app", None),
        ("app_rw", GrantTargetKind.TABLE, "app", "keep"),
        ("app_rw", GrantTargetKind.TABLE, "desk", "item"),
    } == grant_keys


@pytest.mark.parametrize(
    ("cur_pol", "des_pol", "expect_replace"),
    [
        pytest.param(
            pgm.PolicySnapshot(name="p", cmd=PolicyCmd.SELECT, roles=(), using_sql="true"),
            pgm.PolicySnapshot(name="p", cmd=PolicyCmd.SELECT, roles=("PUBLIC",), using_sql="true"),
            False,
            id="empty-roles-equals-public",
        ),
        pytest.param(
            pgm.PolicySnapshot(name="p", cmd=PolicyCmd.SELECT, roles=("public",), using_sql="true"),
            pgm.PolicySnapshot(name="p", cmd=PolicyCmd.SELECT, roles=("PUBLIC",), using_sql="true"),
            False,
            id="lowercase-public-equals-public",
        ),
        pytest.param(
            pgm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("app_rw", "public"), using_sql="true"
            ),
            pgm.PolicySnapshot(name="p", cmd=PolicyCmd.SELECT, roles=("PUBLIC",), using_sql="true"),
            False,
            id="public-absorbs-named-role",
        ),
        pytest.param(
            pgm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("app_rw", "app_ro"), using_sql="true"
            ),
            pgm.PolicySnapshot(
                name="p", cmd=PolicyCmd.SELECT, roles=("app_ro", "app_rw"), using_sql="true"
            ),
            False,
            id="role-order-normalized",
        ),
        pytest.param(
            pgm.PolicySnapshot(name="p", cmd=PolicyCmd.SELECT, roles=("app_rw",), using_sql="true"),
            pgm.PolicySnapshot(name="p", cmd=PolicyCmd.SELECT, roles=("PUBLIC",), using_sql="true"),
            True,
            id="named-role-vs-public-replaces",
        ),
        pytest.param(
            pgm.PolicySnapshot(name="p", permissive=True, cmd=PolicyCmd.SELECT, using_sql="true"),
            pgm.PolicySnapshot(name="p", permissive=False, cmd=PolicyCmd.SELECT, using_sql="true"),
            True,
            id="permissive-flip-replaces",
        ),
        pytest.param(
            pgm.PolicySnapshot(name="p", cmd=PolicyCmd.SELECT, using_sql="true"),
            pgm.PolicySnapshot(name="p", cmd=PolicyCmd.DELETE, using_sql="true"),
            True,
            id="cmd-change-replaces",
        ),
        pytest.param(
            pgm.PolicySnapshot(
                name="p", cmd=PolicyCmd.UPDATE, using_sql="true", with_check_sql="id > 0"
            ),
            pgm.PolicySnapshot(
                name="p", cmd=PolicyCmd.UPDATE, using_sql="true", with_check_sql="id > 1"
            ),
            True,
            id="with-check-change-replaces",
        ),
    ],
)
def test_policy_signature_normalization_matrix(
    cur_pol: pgm.PolicySnapshot,
    des_pol: pgm.PolicySnapshot,
    expect_replace: bool,
) -> None:
    base = pgm.TableSnapshot(
        name="item", schema="app", columns=(_col("id", primary_key=True),), rls_enabled=True
    )
    cur = pgm.SchemaSnapshot(schema="app", tables={"item": replace(base, policies=(cur_pol,))})
    des = pgm.SchemaSnapshot(schema="app", tables={"item": replace(base, policies=(des_pol,))})
    ops = pgm.diff_snapshots(cur, des)
    if expect_replace:
        assert [op.op_kind for op in ops] == ["drop_policy", "create_policy"]
    else:
        assert ops == ()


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
    old_type: str | None,
    new_type: str,
    is_safe: bool,
) -> None:
    op = pgm.AlterColumnType(table="app.item", column="val", old_type=old_type, new_type=new_type)
    hazards = op.hazards(is_new_table=False)
    step = pgm.compile_plan((op,), schema="app").steps[0]
    if is_safe:
        assert hazards == ()
        assert step.hazard_level is pgm.HazardLevel.LOCK_SENSITIVE
    else:
        assert [(h.level, h.code, h.table) for h in hazards] == [
            (pgm.HazardLevel.DESTRUCTIVE, "alter_column_type_rewrite", "app.item")
        ]
        assert step.hazard_level is pgm.HazardLevel.DESTRUCTIVE

from dataclasses import replace

import pytest

import pgdorm.migrate as pgm
import pgdorm.migrate._plan as pgm_plan

pytestmark = pytest.mark.unit


def _col(
    name: str,
    pg_type: str = "bigint",
    *,
    nullable: bool = False,
    primary_key: bool = False,
    not_null_constraint: str | None = None,
) -> pgm.ColumnSnapshot:
    return pgm.ColumnSnapshot(
        name=name,
        pg_type=pg_type,
        nullable=nullable,
        primary_key=primary_key,
        not_null_constraint=not_null_constraint,
    )


def test_timestamp6_and_time6_types_equal_unparameterized_defaults() -> None:
    cur = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "event": pgm.TableSnapshot(
                name="event",
                columns=(
                    _col("event_id", primary_key=True),
                    _col("ts_tz", "timestamp(6) with time zone"),
                    _col("ts_ntz", "timestamp(6) without time zone"),
                    _col("t_ntz", "time(6) without time zone"),
                    _col("t_tz", "time(6) with time zone"),
                    _col("ts_arr", "timestamp(6) with time zone[]"),
                    _col("ts_p3", "timestamp(3) with time zone"),
                ),
            )
        },
    )
    des = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "event": pgm.TableSnapshot(
                name="event",
                columns=(
                    _col("event_id", primary_key=True),
                    _col("ts_tz", "timestamp with time zone"),
                    _col("ts_ntz", "timestamp without time zone"),
                    _col("t_ntz", "time without time zone"),
                    _col("t_tz", "time with time zone"),
                    _col("ts_arr", "timestamp with time zone[]"),
                    _col("ts_p3", "timestamp with time zone"),
                ),
            )
        },
    )
    ops = pgm.diff_snapshots(cur, des)
    assert len(ops) == 1
    assert isinstance(ops[0], pgm.AlterColumnType)
    assert ops[0].column == "ts_p3"


def test_diff_table_indexes_uses_canonicalized_where_and_exprs() -> None:
    cols = (
        _col("account_id", primary_key=True),
        _col("tenant_id", "bigint"),
        _col("status", "text"),
        _col("email", "character varying(255)"),
    )
    live_indexes = (
        pgm.IndexSnapshot(
            name="ix_account_active",
            columns=("tenant_id",),
            where_sql="((status)::text = 'active'::text)",
        ),
        pgm.IndexSnapshot(
            name="ix_account_email_lower",
            columns=("tenant_id", "expr_deadbeef"),
            exprs=(None, "lower((email)::text)"),
        ),
    )
    des_indexes = (
        pgm.IndexSnapshot(
            name="ix_account_active",
            columns=("tenant_id",),
            where_sql="status = 'active'",
        ),
        pgm.IndexSnapshot(
            name="ix_account_email_lower",
            columns=("tenant_id", "expr_cafebabe"),
            exprs=(None, "lower(email)"),
        ),
    )
    cur = pgm.SchemaSnapshot(
        schema="public",
        tables={"account": pgm.TableSnapshot(name="account", columns=cols, indexes=live_indexes)},
    )
    des = pgm.SchemaSnapshot(
        schema="public",
        tables={"account": pgm.TableSnapshot(name="account", columns=cols, indexes=des_indexes)},
    )
    canon_des = replace(
        des,
        tables={
            "account": replace(
                des.tables["account"],
                indexes=(
                    replace(
                        des_indexes[0],
                        where_sql="((status)::text = 'active'::text)",
                    ),
                    replace(
                        des_indexes[1],
                        exprs=(None, "lower((email)::text)"),
                    ),
                ),
            )
        },
    )

    assert pgm.diff_snapshots(cur, des, canonical_desired=canon_des) == ()


def test_backfill_enum_fk_op_apply_hazards_deps_and_compile() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "member": pgm.TableSnapshot(
                name="member",
                columns=(
                    _col("member_id", primary_key=True),
                    _col("role", "public.member_role"),
                    _col("member_role_type_id", "integer", nullable=True),
                ),
            ),
            "member_role_type": pgm.TableSnapshot(
                name="member_role_type",
                columns=(
                    _col("member_role_type_id", "integer", primary_key=True),
                    _col("code", "text"),
                ),
                type_seeds=(("1", "admin"), ("2", "guest")),
            ),
        },
    )
    op = pgm_plan.BackfillEnumFk(
        table="member",
        fk_col="member_role_type_id",
        old_col="role",
        type_table="member_role_type",
        type_pk="member_role_type_id",
    )
    assert op.apply(snap) == snap
    assert op.hazards(is_new_table=False) == ()
    assert op.provides("public") == frozenset(
        {
            pgm_plan.OperationDependency(
                kind="backfill",
                schema="public",
                table="member",
                name="member_role_type_id",
                state=pgm.enums.DependencyState.PRESENT,
            ),
            pgm_plan.OperationDependency(
                kind="col_dep",
                schema="public",
                table="member",
                name="role",
                state=pgm.enums.DependencyState.ABSENT,
            ),
        }
    )
    assert op.requires("public", known_cols_by_table={}) == frozenset(
        {
            pgm_plan.OperationDependency(
                kind="table",
                schema="public",
                table="member",
                name="",
                state=pgm.enums.DependencyState.PRESENT,
            ),
            pgm_plan.OperationDependency(
                kind="col",
                schema="public",
                table="member",
                name="member_role_type_id",
                state=pgm.enums.DependencyState.PRESENT,
            ),
            pgm_plan.OperationDependency(
                kind="table",
                schema="public",
                table="member_role_type",
                name="",
                state=pgm.enums.DependencyState.PRESENT,
            ),
            pgm_plan.OperationDependency(
                kind="type_seeds",
                schema="public",
                table="member_role_type",
                name="",
                state=pgm.enums.DependencyState.PRESENT,
            ),
        }
    )
    plan = pgm.compile_plan(
        version="20260101_abcdef",
        title="backfill enum",
        ops=(op,),
        schema="public",
    )
    assert len(plan.steps) == 1
    assert plan.steps[0].lock_mode is pgm.LockMode.NONE
    assert plan.steps[0].sql == (
        "UPDATE public.member\n"
        "SET member_role_type_id = _tt.member_role_type_id\n"
        "FROM public.member_role_type AS _tt\n"
        "WHERE public.member.role::TEXT = _tt.code"
    )


def test_build_adoption_ops_emits_lossless_enum_backfill_ordering() -> None:
    live = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "users": pgm.TableSnapshot(
                name="users",
                columns=(
                    _col("id", primary_key=True),
                    _col("role", "public.user_role", nullable=False),
                    _col("backup_status", "public.status", nullable=True),
                    _col("kept_enum", "public.kept_kind", nullable=True),
                    _col("orphan_enum", "public.orphan_kind", nullable=True),
                    _col("dropped_note", "text", nullable=True),
                    _col("note", "text", nullable=True),
                ),
            ),
        },
    )
    user_role_tt = pgm.TableSnapshot(
        name="user_role_type",
        columns=(_col("user_role_type_id", "integer", primary_key=True), _col("code", "text")),
        type_seeds=(("1", "admin"), ("2", "member")),
    )
    status_v2_tt = pgm.TableSnapshot(
        name="status_v2_type",
        columns=(_col("status_v2_type_id", "integer", primary_key=True), _col("code", "text")),
        type_seeds=(("1", "active"), ("2", "paused")),
    )
    orphan_tt = pgm.TableSnapshot(
        name="orphan_kind_type",
        columns=(_col("orphan_kind_type_id", "integer", primary_key=True), _col("code", "text")),
        type_seeds=(("1", "x"),),
    )
    desired = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "user_role_type": user_role_tt,
            "status_v2_type": status_v2_tt,
            "orphan_kind_type": orphan_tt,
            "user": pgm.TableSnapshot(
                name="user",
                columns=(
                    _col("user_id", primary_key=True),
                    _col(
                        "user_role_type_id",
                        "integer",
                        nullable=False,
                        not_null_constraint="nn_user_role_type_id",
                    ),
                    _col("status_v2_type_id", "integer", nullable=True),
                    _col("kept_enum", "public.kept_kind", nullable=True),
                    _col("note", "text", nullable=True),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_user_user_role_type_id",
                        columns=("user_role_type_id",),
                        ref_schema="public",
                        ref_table="user_role_type",
                        ref_columns=("user_role_type_id",),
                    ),
                    pgm.FkSnapshot(
                        name="fk_user_status_v2_type_id",
                        columns=("status_v2_type_id",),
                        ref_schema="public",
                        ref_table="status_v2_type",
                        ref_columns=("status_v2_type_id",),
                    ),
                ),
            ),
        },
    )
    adoption = pgm.AdoptionMap(
        tables={"users": pgm.TableMapping(target="user", columns={"id": "user_id"})},
        enum_types={
            "public.user_role": ("admin", "member"),
            "public.status": ("active", "paused"),
            "public.kept_kind": ("k1",),
            "public.orphan_kind": ("x",),
            "public.missing_kind": ("m1",),
        },
    )

    ops = pgm.build_adoption_ops(live, desired, adoption)
    pos = {
        (op.op_kind, op.target_table, getattr(op, "column", getattr(op, "fk_col", None))): i
        for i, op in enumerate(ops)
    }

    # Verify nullable AddColumn for NOT NULL target column.
    add_role = next(
        op for op in ops if isinstance(op, pgm.AddColumn) and op.column.name == "user_role_type_id"
    )
    assert add_role.column.nullable is True

    # Verify BackfillEnumFk emitted for both role (NOT NULL) and backup_status (nullable).
    backfills = [op for op in ops if isinstance(op, pgm_plan.BackfillEnumFk)]
    assert {(b.fk_col, b.old_col, b.type_table) for b in backfills} == {
        ("user_role_type_id", "role", "user_role_type"),
        ("status_v2_type_id", "backup_status", "status_v2_type"),
    }

    # Verify SetNotNull emitted ONLY for the NOT NULL target column, after backfill.
    set_nns = [op for op in ops if isinstance(op, pgm.SetNotNull)]
    assert [(op.table, op.column, op.constraint_name) for op in set_nns] == [
        ("user", "user_role_type_id", "nn_user_role_type_id")
    ]

    # Verify strict dependency order: CreateTable -> SyncTypeTable -> Backfill -> SetNotNull / Drop.
    idx_ct_role = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.CreateTable) and op.table.name == "user_role_type"
    )
    idx_sync_role = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.SyncTypeTable) and op.table == "user_role_type"
    )
    idx_add_role = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.AddColumn) and op.column.name == "user_role_type_id"
    )
    idx_bf_role = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm_plan.BackfillEnumFk) and op.fk_col == "user_role_type_id"
    )
    idx_nn_role = pos[("set_not_null", "user", "user_role_type_id")]
    idx_drop_role = pos[("drop_column", "user", "role")]
    assert idx_ct_role < idx_sync_role < idx_bf_role
    assert idx_add_role < idx_bf_role < idx_nn_role
    assert idx_bf_role < idx_drop_role

    # Verify in-memory replay reaches desired nullability cleanly.
    replayed = pgm.apply_ops(live, ops)
    assert replayed.tables["user"].column_map()["user_role_type_id"].nullable is False
    assert replayed.tables["user"].column_map()["status_v2_type_id"].nullable is True

    # Also cover the case where adoption.enum_types has no matching desired TypeTable.
    no_tt_ops = pgm.build_adoption_ops(
        live,
        replace(
            desired,
            tables={"user": replace(desired.tables["user"], foreign_keys=())},
        ),
        replace(adoption, enum_types={"public.missing_kind": ("m1",)}),
    )
    assert not any(isinstance(op, pgm_plan.BackfillEnumFk) for op in no_tt_ops)


def test_composite_fk_unique_set_matching_and_adoption_ordering() -> None:
    # 1. Direct order_ops_by_dependencies with reversed composite FK target columns.
    add_fk = pgm.AddForeignKey(
        table="child",
        fk=pgm.FkSnapshot(
            name="fk_child_parent",
            columns=("partition_id", "parent_id"),
            ref_schema="public",
            ref_table="parent",
            ref_columns=("partition_id", "id"),
        ),
    )
    add_uq = pgm.AddUnique(
        table="parent",
        unique=pgm.UniqueSnapshot(name="uq_parent_id_part", columns=("id", "partition_id")),
    )
    ordered = pgm.order_ops_by_dependencies([add_fk, add_uq], schema="public")
    assert ordered == [add_uq, add_fk]

    # 2. CreateTable with inline composite FK targeting reversed-order AddUnique gets deferred.
    ct_child = pgm.CreateTable(
        table=pgm.TableSnapshot(
            name="child",
            columns=(
                _col("child_id", primary_key=True),
                _col("partition_id"),
                _col("parent_id"),
            ),
            foreign_keys=(add_fk.fk,),
        )
    )
    deferred = pgm.order_ops_by_dependencies([ct_child, add_uq], schema="public")
    assert deferred.index(add_uq) < next(
        i for i, op in enumerate(deferred) if isinstance(op, pgm.AddForeignKey)
    )

    # 3. build_adoption_ops marks reversed-order AddUnique as transactional_only=True
    #    and orders AddUnique before AddForeignKey.
    live = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "builds": pgm.TableSnapshot(
                name="builds",
                columns=(
                    _col("id", primary_key=True),
                    _col("partition_id", primary_key=True),
                ),
                primary_key_columns=("id", "partition_id"),
                primary_key_name="builds_pkey",
            ),
            "build_logs": pgm.TableSnapshot(
                name="build_logs",
                columns=(
                    _col("id", primary_key=True),
                    _col("partition_id"),
                    _col("build_id"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_logs_build",
                        columns=("partition_id", "build_id"),
                        ref_schema="public",
                        ref_table="builds",
                        ref_columns=("partition_id", "id"),
                    ),
                ),
            ),
        },
    )
    desired = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "build": pgm.TableSnapshot(
                name="build",
                columns=(
                    _col("build_id", primary_key=True),
                    _col("legacy_id"),
                    _col("partition_id"),
                ),
                unique_constraints=(
                    pgm.UniqueSnapshot(
                        name="uq_build_legacy_part", columns=("legacy_id", "partition_id")
                    ),
                ),
            ),
            "build_log": pgm.TableSnapshot(
                name="build_log",
                columns=(
                    _col("build_log_id", primary_key=True),
                    _col("partition_id"),
                    _col("build_id"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_logs_build",
                        columns=("partition_id", "build_id"),
                        ref_schema="public",
                        ref_table="build",
                        ref_columns=("partition_id", "legacy_id"),
                    ),
                ),
            ),
        },
    )
    adoption = pgm.AdoptionMap(
        tables={
            "builds": pgm.TableMapping(
                target="build",
                columns={"id": "legacy_id"},
                pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE,
            ),
            "build_logs": pgm.TableMapping(
                target="build_log",
                columns={"id": "build_log_id"},
            ),
        }
    )
    adopt_ops = pgm.build_adoption_ops(live, desired, adoption)
    uq_idx, uq_op = next((i, op) for i, op in enumerate(adopt_ops) if isinstance(op, pgm.AddUnique))
    fk_idx = next(i for i, op in enumerate(adopt_ops) if isinstance(op, pgm.AddForeignKey))
    assert uq_op.transactional_only is True
    assert uq_idx < fk_idx

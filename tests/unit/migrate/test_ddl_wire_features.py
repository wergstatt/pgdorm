from dataclasses import replace

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from tests.test_support.dorm import DoorEvent, Guest, RoomAvailability

pytestmark = pytest.mark.unit


def test_nd_array_type_resolution_and_auto_check() -> None:
    resolved_2d = pg.model._types.resolve_pg_type(list[list[pg.Int4]], col_origin=pg.Col)
    assert resolved_2d.pg_type == "int4[][]"
    assert resolved_2d.array_dims == 2

    resolved_3d = pg.model._types.resolve_pg_type(list[list[list[str]]], col_origin=pg.Col)
    assert resolved_3d.pg_type == "text[][][]"
    assert resolved_3d.array_dims == 3


def test_unlogged_table_lint_and_ddl() -> None:
    assert RoomAvailability.__pg_unlogged__ is True
    assert RoomAvailability._to_ir_spec().unlogged is True

    with pytest.raises(pg.SchemaLintError, match=r"unlogged=True.*temp=True"):

        class BadTempUnlogged(pg.Table, unlogged=True, temp=True):
            bad_temp_unlogged_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match=r"unlogged=True.*PartitionBy"):

        class BadPartUnlogged(pg.Table, schema="dorm", unlogged=True):
            bad_part_unlogged_id: pg.Col[int] = pg.pk()
            bucket: pg.Col[int]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.PartitionBy(strategy=pg.enums.PartitionStrategy.HASH, columns=("bucket",)),
                )


def test_ddl_fragment_validation_multischema_keying_and_drift_guards() -> None:
    bad_idx = pgm.CreateIndex(
        table="region",
        index=pgm.IndexSnapshot(
            name="ix_bad", columns=("code",), opclass="text_ops); DROP TABLE x"
        ),
    )
    with pytest.raises(ValueError, match="Invalid index opclass"):
        pgm.compile_plan([bad_idx], schema="core")

    for bad_expr in ("true; SELECT 1", "true)", "(true", "'unclosed"):
        bad_chk = pgm.AddCheck(
            table="region", check=pgm.CheckSnapshot(name="ck_bad", expr_sql=bad_expr)
        )
        with pytest.raises(ValueError, match="Invalid CHECK"):
            pgm.compile_plan([bad_chk], schema="core")

    # Multi-schema identical table names target only the mutated schema.
    cols = (
        pgm.ColumnSnapshot(name="region_id", pg_type="bigint", primary_key=True, identity=True),
        pgm.ColumnSnapshot(name="note", pg_type="text", nullable=True),
    )
    t1 = pgm.TableSnapshot(name="region", schema="tenant_a", columns=cols)
    t2 = pgm.TableSnapshot(name="region", schema="tenant_b", columns=cols)
    cur = pgm.SchemaSnapshot(
        schema="tenant_a",
        schemas=("tenant_a", "tenant_b"),
        tables={"tenant_a.region": t1, "tenant_b.region": t2},
    )
    des = replace(
        cur, tables={"tenant_a.region": replace(t1, columns=cols[:1]), "tenant_b.region": t2}
    )
    ops = pgm.diff_snapshots(cur, des)
    plan = pgm.compile_plan(ops, schema="tenant_a", current_snapshot=cur, target_snapshot=des)
    assert "tenant_a.region" in (plan.steps[0].sql or "")
    assert "tenant_b" not in (plan.steps[0].sql or "")

    # Drift detection covers wiped TypeTable seeds, RLS state, policies, and DropConstraint.
    rec_t = replace(
        t1,
        type_seeds=(("1", "a"),),
        rls_enabled=True,
        rls_forced=True,
        policies=(pgm.PolicySnapshot(name="p1"),),
    )
    drift = pgm.detect_drift(
        pgm.SchemaSnapshot(schema="tenant_a", tables={"region": rec_t}),
        pgm.SchemaSnapshot(schema="tenant_a", tables={"region": t1}),
    )
    assert {item.kind for item in drift.items} >= {"sync_type_table", "enable_rls", "create_policy"}
    assert pgm.DropConstraint(table="missing", name="ck").provides("core", current=cur)


def test_existing_table_index_diff_propagates_partitioned_flag() -> None:
    des = pgm.snapshot_from_tables(Guest, schema="dorm")
    part_des = pgm.snapshot_from_tables(DoorEvent, schema="ops")
    part_cur = replace(
        part_des,
        tables={"door_event": replace(part_des.tables["door_event"], indexes=())},
    )
    part_idx_ops = [
        op for op in pgm.diff_snapshots(part_cur, part_des) if isinstance(op, pgm.CreateIndex)
    ]
    assert part_idx_ops
    assert all(op.partitioned is True for op in part_idx_ops)

    plain_cur = replace(des, tables={"guest": replace(des.tables["guest"], indexes=())})
    plain_idx_ops = [
        op for op in pgm.diff_snapshots(plain_cur, des) if isinstance(op, pgm.CreateIndex)
    ]
    assert plain_idx_ops
    assert all(op.partitioned is False for op in plain_idx_ops)


def test_non_btree_and_expression_index_snapshots() -> None:
    gin_snap = pgm.IndexSnapshot(
        name="ix_guest_email_gin",
        columns=("email",),
        using="gin",
        opclass="gin_trgm_ops",
        exprs=("lower(email)",),
    )
    assert pgm.IndexSnapshot.from_dict(gin_snap.to_dict()) == gin_snap
    plan = pgm.compile_plan([pgm.CreateIndex(table="guest", index=gin_snap)], schema="dorm")
    step_sql = plan.steps[0].sql or ""
    assert "USING gin" in step_sql
    assert "gin_trgm_ops" in step_sql
    assert "(lower(email))" in step_sql

    with pytest.raises(pg.SchemaLintError, match="Duplicate index name"):

        class DupExprIdx(pg.Table, schema="dorm"):
            dup_expr_idx_id: pg.Col[int] = pg.pk()
            email: pg.Col[str]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Index(pg.func("lower", cls.email)),
                    pg.Index(pg.func("lower", cls.email)),
                )

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._exec as pgm_exec
from tests.test_support.dorm import (
    Booking,
    Dormitory,
    Guest,
    Region,
    Room,
    SecurityDeskLog,
    StageGuestFeed,
)

pytestmark = pytest.mark.unit


def test_migration_app_schemas_single_and_multi() -> None:
    empty_app = pgm.MigrationApp(schemas=("app",), tables=())
    assert empty_app.schemas == ("app",)
    assert empty_app.schema == "app"
    assert empty_app.lock_policy == pgm.LockPolicy()

    multi_app = pgm.MigrationApp(
        schemas=("core", "desk", "ops"), tables=(Region, Dormitory, Room, Guest, Booking)
    )
    assert multi_app.schemas == ("core", "desk", "ops")


def test_multischema_diff_emits_create_schema_and_breaks_cross_schema_fk_cycle() -> None:
    col_a = pgm.ColumnSnapshot(name="a_id", pg_type="bigint", primary_key=True, identity=True)
    col_b_fk = pgm.ColumnSnapshot(name="b_id", pg_type="bigint", nullable=True)
    col_b = pgm.ColumnSnapshot(name="b_id", pg_type="bigint", primary_key=True, identity=True)
    col_a_fk = pgm.ColumnSnapshot(name="a_id", pg_type="bigint", nullable=True)

    tbl_a = pgm.TableSnapshot(
        name="alpha",
        schema="core",
        columns=(col_a, col_b_fk),
        primary_key_columns=("a_id",),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_alpha_beta",
                columns=("b_id",),
                ref_schema="desk",
                ref_table="beta",
                ref_columns=("b_id",),
            ),
        ),
    )
    tbl_b = pgm.TableSnapshot(
        name="beta",
        schema="desk",
        columns=(col_b, col_a_fk),
        primary_key_columns=("b_id",),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_beta_alpha",
                columns=("a_id",),
                ref_schema="core",
                ref_table="alpha",
                ref_columns=("a_id",),
            ),
        ),
    )
    empty = pgm.SchemaSnapshot(schema="public", schemas=(), tables={})
    desired = pgm.SchemaSnapshot(
        schema="public",
        schemas=("core", "desk"),
        tables={"core.alpha": tbl_a, "desk.beta": tbl_b},
    )
    ops = pgm.diff_snapshots(empty, desired)
    assert isinstance(ops[0], pgm.CreateSchema)
    assert isinstance(ops[1], pgm.CreateSchema)
    assert ops[0].if_not_exists is True
    assert ops[1].if_not_exists is True
    assert {ops[0].schema, ops[1].schema} == {"core", "desk"}
    assert pgm.diff_snapshots(desired, desired) == ()
    fk_ops = [op for op in ops if isinstance(op, pgm.AddForeignKey)]
    assert len(fk_ops) == 1
    assert fk_ops[0].schema in ("core", "desk")


def test_qualified_enum_diff_no_op_and_array_mismatch() -> None:
    cur_tbl = pgm.TableSnapshot(
        name="booking",
        schema="desk",
        columns=(
            pgm.ColumnSnapshot(name="booking_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="status", pg_type="desk.booking_status"),
            pgm.ColumnSnapshot(name="tags", pg_type="desk.booking_status[]"),
        ),
    )
    des_same = pgm.TableSnapshot(
        name="booking",
        schema="desk",
        columns=(
            pgm.ColumnSnapshot(name="booking_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="status", pg_type="booking_status"),
            pgm.ColumnSnapshot(name="tags", pg_type="booking_status[]"),
        ),
    )
    cur = pgm.SchemaSnapshot(schema="desk", tables={"booking": cur_tbl})
    des = pgm.SchemaSnapshot(schema="desk", tables={"booking": des_same})
    assert pgm.diff_snapshots(cur, des) == ()
    # Multi-schema snapshot whose default schema differs from table.schema must use table.schema:
    multi_cur = pgm.SchemaSnapshot(
        schema="public", schemas=("desk",), tables={"desk.booking": cur_tbl}
    )
    multi_des = pgm.SchemaSnapshot(
        schema="public", schemas=("desk",), tables={"desk.booking": des_same}
    )
    assert pgm.diff_snapshots(multi_cur, multi_des) == ()

    des_arr_mismatch = pgm.TableSnapshot(
        name="booking",
        schema="desk",
        columns=(
            pgm.ColumnSnapshot(name="booking_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="status", pg_type="booking_status"),
            pgm.ColumnSnapshot(name="tags", pg_type="desk.booking_status"),
        ),
    )
    ops = pgm.diff_snapshots(
        cur, pgm.SchemaSnapshot(schema="desk", tables={"booking": des_arr_mismatch})
    )
    assert any(isinstance(op, pgm.AlterColumnType) and op.column == "tags" for op in ops)


def test_infer_target_schema_and_resolve_managed_schemas() -> None:
    async def _noop_py(_tx: pg.Transaction) -> None:
        return None

    col = pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True)
    unqualified_tbl = pgm.CreateTable(table=pgm.TableSnapshot(name="item", columns=(col,)))
    qualified_tbl = pgm.CreateTable(
        table=pgm.TableSnapshot(name="room", schema="ops", columns=(col,))
    )
    ext_op = pgm.CreateExtension(name="pg_trgm")
    py_op = pgm.RunPython(name="seed_item", fn=_noop_py, target_table="item")
    py_dotted = pgm.RunPython(name="seed_room", fn=_noop_py, target_table="ops.room")
    bare_add = pgm.AddColumn(table="item", column=pgm.ColumnSnapshot(name="x", pg_type="text"))
    dotted_add = pgm.AddColumn(
        table="desk.guest", column=pgm.ColumnSnapshot(name="x", pg_type="text")
    )
    scoped_drop = pgm.DropTable(table="old_tbl", schema="audit")
    unscoped_drop = pgm.DropTable(table="old_tbl")

    # Priority: explicit schema > search_path > schemas[0] > tables > ops > "public"
    assert (
        pgm_exec.infer_target_schema(
            "core", "ops", schemas=("desk",), tables=(Room,), ops=(qualified_tbl,)
        )
        == "core"
    )
    assert (
        pgm_exec.infer_target_schema(
            None, "ops", schemas=("desk",), tables=(Region,), ops=(qualified_tbl,)
        )
        == "ops"
    )
    assert (
        pgm_exec.infer_target_schema(
            None, None, schemas=("desk", "core"), tables=(Region,), ops=(qualified_tbl,)
        )
        == "desk"
    )
    assert (
        pgm_exec.infer_target_schema(
            None, None, schemas=(), tables=(SecurityDeskLog, StageGuestFeed, Region)
        )
        == "core"
    )
    # Unqualified CreateTable keeps target_schema="public" even when later ops add explicit schemas.
    assert (
        pgm_exec.infer_target_schema(
            None,
            None,
            tables=(SecurityDeskLog, StageGuestFeed),
            ops=(ext_op, unqualified_tbl, pgm.CreateSchema(schema="audit"), qualified_tbl),
        )
        == "public"
    )
    assert (
        pgm_exec.infer_target_schema(
            None,
            None,
            ops=(ext_op, py_op, py_dotted, bare_add, unscoped_drop, qualified_tbl),
        )
        == "ops"
    )
    assert pgm_exec.infer_target_schema(None, None, ops=(pgm.CreateSchema(schema="core"),)) == (
        "core"
    )
    assert pgm_exec.infer_target_schema(None, None, ops=(scoped_drop,)) == "audit"
    assert pgm_exec.infer_target_schema(None, None, ops=(dotted_add,)) == "desk"
    assert pgm_exec.infer_target_schema(None, None, ops=(ext_op, bare_add)) == "public"
    assert pgm_exec.infer_target_schema(None, None) == "public"

    with pytest.raises(pg.SchemaLintError, match="reserved"):
        pgm_exec.infer_target_schema("_pgdorm", None)

    # resolve_managed_schemas: explicit schemas override, full-chain ops merge, and fallback
    assert pgm_exec.resolve_managed_schemas(
        "public", (Region,), schemas=("desk", "core", "desk")
    ) == ("desk", "core")
    assert pgm_exec.resolve_managed_schemas(
        "public", (SecurityDeskLog, StageGuestFeed, Region, Room)
    ) == ("core", "ops")
    # Pure explicit-schema ops do not pull target_schema="public" into managed_schemas
    # (even when RunPython carries a target_table).
    assert pgm_exec.resolve_managed_schemas(
        "public",
        (),
        ops=(pgm.CreateSchema(schema="core"), qualified_tbl, dotted_add, ext_op, py_op, py_dotted),
    ) == ("core", "desk", "ops")
    # Mixed unqualified table ops + explicit-schema ops keep target_schema in managed_schemas.
    assert pgm_exec.resolve_managed_schemas(
        "public",
        (),
        ops=(unqualified_tbl, pgm.CreateSchema(schema="audit"), scoped_drop, bare_add),
    ) == ("audit", "public")
    assert pgm_exec.resolve_managed_schemas("core", (Region,), ops=(qualified_tbl,)) == (
        "core",
        "ops",
    )
    assert pgm_exec.resolve_managed_schemas("core", (), ops=(ext_op, py_op)) == ("core",)
    with pytest.raises(pg.SchemaLintError, match="reserved"):
        pgm_exec.resolve_managed_schemas("public", (), schemas=("_pgdorm",))
    with pytest.raises(pg.SchemaLintError, match="reserved"):
        pgm_exec.resolve_managed_schemas("public", (), ops=(pgm.CreateSchema(schema="_pgdorm"),))


async def test_migration_app_async_methods_policy_and_write_pool_guard() -> None:
    m1 = pgm.Migration(version="20261203_aaaaaa", title="init_core", ops=())
    app = pgm.MigrationApp(
        schemas=("core", "ops"),
        tables=(Region, Dormitory, Room),
        migrations=(m1,),
        policy=pgm.MigrationPolicy(
            ignore_tables=frozenset({"legacy_audit"}),
            online=False,
            lock_policy=pgm.LockPolicy(lock_timeout="5s"),
        ),
    )
    pol = app._effective_policy(None)
    assert pol.schemas == ("core", "ops")
    assert pol.online is False
    assert pol.ignore_tables == frozenset({"legacy_audit"})
    assert pol.lock_policy.lock_timeout == "5s"
    assert app.online is False
    assert app.ignore_tables == frozenset({"legacy_audit"})
    assert app.lock_policy.lock_timeout == "5s"

    bad_pool = object()
    with pytest.raises(TypeError, match=r"read-write `pgdorm\.Pool`"):
        await app.plan(bad_pool)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"read-write `pgdorm\.Pool`"):
        await app.upgrade(bad_pool)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"read-write `pgdorm\.Pool`"):
        await app.upgrade(bad_pool, migrations=())  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"read-write `pgdorm\.Pool`"):
        await app.sync(bad_pool, title="sync_test")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"read-write `pgdorm\.Pool`"):
        await app.baseline(bad_pool, as_of=m1)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"read-write `pgdorm\.Pool`"):
        await app.check_drift(bad_pool)  # ty: ignore[invalid-argument-type]

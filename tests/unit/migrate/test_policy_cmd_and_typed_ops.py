"""Unit tests for PolicyCmd validation, RLS dependency ordering, and uniform typed ops."""

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.migrate._plan import compute_checksum, op_to_dict
from pgdorm.migrate.enums import PolicyCmd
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


def test_policy_cmd_enum_and_create_policy_validation() -> None:
    assert pgm.PolicyCmd is PolicyCmd
    assert pgm.enums.PolicyCmd is PolicyCmd
    assert [m.value for m in PolicyCmd] == ["ALL", "SELECT", "INSERT", "UPDATE", "DELETE"]

    # Every command accepts its permitted clauses and normalizes string cmd to PolicyCmd
    p_all = pgm.CreatePolicy(
        table=Dormitory,
        name="p_all",
        using=Dormitory.dormitory_id > 0,
        with_check=Dormitory.dormitory_id > 0,
        cmd=PolicyCmd.ALL,
    )
    p_all_str = pgm.CreatePolicy(
        table="core.dormitory",
        name="p_all",
        using=Dormitory.dormitory_id > 0,
        with_check=Dormitory.dormitory_id > 0,
        cmd=" all ",
    )
    assert p_all.cmd is PolicyCmd.ALL
    assert p_all == p_all_str
    assert op_to_dict(p_all) == op_to_dict(p_all_str)
    assert compute_checksum("20260601_aaaaaa", (p_all,)) == compute_checksum(
        "20260601_aaaaaa", (p_all_str,)
    )

    p_sel = pgm.CreatePolicy(
        table=Dormitory, name="p_sel", using=Dormitory.dormitory_id > 0, cmd=PolicyCmd.SELECT
    )
    p_ins = pgm.CreatePolicy(
        table=Dormitory, name="p_ins", with_check=Dormitory.dormitory_id > 0, cmd="insert"
    )
    p_upd_u = pgm.CreatePolicy(
        table=Dormitory, name="p_upd_u", using=Dormitory.dormitory_id > 0, cmd=PolicyCmd.UPDATE
    )
    p_upd_wc = pgm.CreatePolicy(
        table=Dormitory,
        name="p_upd_wc",
        with_check=Dormitory.dormitory_id > 0,
        cmd=PolicyCmd.UPDATE,
    )
    p_del = pgm.CreatePolicy(
        table=Dormitory, name="p_del", using=Dormitory.dormitory_id > 0, cmd=PolicyCmd.DELETE
    )
    assert (p_sel.cmd, p_ins.cmd, p_upd_u.cmd, p_upd_wc.cmd, p_del.cmd) == (
        PolicyCmd.SELECT,
        PolicyCmd.INSERT,
        PolicyCmd.UPDATE,
        PolicyCmd.UPDATE,
        PolicyCmd.DELETE,
    )

    # PolicySnapshot JSON/dict round-trip works seamlessly with PolicyCmd values
    snap_pol = pgm.PolicySnapshot(
        name="p_sel",
        permissive=True,
        cmd=PolicyCmd.SELECT,
        roles=("PUBLIC",),
        using_sql="dormitory_id > 0",
    )
    assert pgm.PolicySnapshot.from_dict(snap_pol.to_dict()) == snap_pol

    # Empty / whitespace policy name rejected
    with pytest.raises(ValueError, match="non-empty policy `name`"):
        pgm.CreatePolicy(table=Dormitory, name="", using=pg.lit(True))
    with pytest.raises(ValueError, match="non-empty policy `name`"):
        pgm.CreatePolicy(table=Dormitory, name="   ", using=pg.lit(True))

    # Invalid cmd string or non-str rejected
    with pytest.raises(ValueError, match="invalid RLS policy command"):
        pgm.CreatePolicy(table=Dormitory, name="p_bad", using=pg.lit(True), cmd="MERGE")
    with pytest.raises(ValueError, match="invalid RLS policy command"):
        pgm.CreatePolicy(
            table=Dormitory,
            name="p_bad_type",
            using=pg.lit(True),
            cmd=123,  # ty: ignore[invalid-argument-type]
        )

    # PostgreSQL clause matrix: FOR INSERT forbids using; FOR SELECT/DELETE forbid with_check
    with pytest.raises(ValueError, match=r"PolicyCmd\.INSERT forbids `using`"):
        pgm.CreatePolicy(
            table=Dormitory,
            name="p_ins_bad",
            using=Dormitory.dormitory_id > 0,
            with_check=Dormitory.dormitory_id > 0,
            cmd=PolicyCmd.INSERT,
        )
    with pytest.raises(ValueError, match=r"PolicyCmd\.SELECT forbids `with_check`"):
        pgm.CreatePolicy(
            table=Dormitory,
            name="p_sel_bad",
            using=Dormitory.dormitory_id > 0,
            with_check=Dormitory.dormitory_id > 0,
            cmd=PolicyCmd.SELECT,
        )
    with pytest.raises(ValueError, match=r"PolicyCmd\.DELETE forbids `with_check`"):
        pgm.CreatePolicy(
            table=Dormitory,
            name="p_del_bad",
            with_check=Dormitory.dormitory_id > 0,
            cmd=PolicyCmd.DELETE,
        )
    with pytest.raises(ValueError, match="requires at least one of"):
        pgm.CreatePolicy(table=Dormitory, name="p_empty", cmd=PolicyCmd.UPDATE)


def test_rls_op_dependency_ordering() -> None:
    snap = pgm.snapshot_from_tables(Region, Dormitory, schema="core")
    create_region = pgm.CreateTable(table=snap.tables["region"])
    create_dorm = pgm.CreateTable(table=snap.tables["dormitory"])
    enable_rls = pgm.EnableRls(table=Dormitory, force=False)
    force_rls = pgm.ForceRls(table=Dormitory, force=True)
    create_pol = pgm.CreatePolicy(
        table=Dormitory,
        name="dorm_iso",
        using=Dormitory.region_id > 0,
        with_check=Dormitory.dormitory_id > 0,
        cmd=PolicyCmd.ALL,
    )

    # Reversed input orders deterministically: CreateTable -> EnableRls -> ForceRls -> CreatePolicy
    ordered = pgm.order_ops_by_dependencies(
        (create_pol, force_rls, enable_rls, create_dorm, create_region),
        schema="core",
    )
    assert [op.op_kind for op in ordered] == [
        "create_table",
        "create_table",
        "enable_rls",
        "force_rls",
        "create_policy",
    ]
    assert ordered[0] == create_region
    assert ordered[1] == create_dorm

    # EnableRls(force=True) also orders CreateTable -> EnableRls -> CreatePolicy
    ordered_forced = pgm.order_ops_by_dependencies(
        (create_pol, pgm.EnableRls(table=Dormitory, force=True), create_dorm, create_region),
        schema="core",
    )
    assert [op.op_kind for op in ordered_forced] == [
        "create_table",
        "create_table",
        "enable_rls",
        "create_policy",
    ]

    # Teardown orders DropPolicy -> DisableRls regardless of input order
    drop_p1 = pgm.DropPolicy(table=Dormitory, name="p1")
    drop_p2 = pgm.DropPolicy(table=Dormitory, name="p2")
    disable_rls = pgm.DisableRls(table=Dormitory, disable=True, no_force=True)
    teardown = pgm.order_ops_by_dependencies((disable_rls, drop_p1, drop_p2), schema="core")
    assert teardown == [drop_p1, drop_p2, disable_rls]

    # Exercise ForceRls(force=False) and DisableRls(disable=False, no_force=False) dep hooks
    unforce = pgm.ForceRls(table=Dormitory, force=False)
    noop_disable = pgm.DisableRls(table=Dormitory, disable=False, no_force=False)
    assert pgm.order_ops_by_dependencies((unforce, noop_disable), schema="core") == [
        unforce,
        noop_disable,
    ]

    # Policy replacement orders DropPolicy -> CreatePolicy for the same policy name
    replace_pol = pgm.order_ops_by_dependencies(
        (create_pol, pgm.DropPolicy(table=Dormitory, name="dorm_iso")),
        schema="core",
    )
    assert [op.op_kind for op in replace_pol] == ["drop_policy", "create_policy"]

    # Policy referencing a newly added column waits for AddColumn
    add_col = pgm.AddColumn(
        table=Dormitory,
        column=pgm.ColumnSnapshot(name="tenant_tag", pg_type="text", nullable=True),
    )
    pol_using_new_col = pgm.CreatePolicy(
        table=Dormitory,
        name="p_new_col",
        using=pg.cast(pg.func("current_setting", "app.tag", True), "text") == Dormitory.name,
        cmd=PolicyCmd.SELECT,
    )
    add_and_pol = pgm.order_ops_by_dependencies((pol_using_new_col, add_col), schema="core")
    assert [op.op_kind for op in add_and_pol] == ["create_policy", "add_column"]

    pol_on_added = pgm.CreatePolicy(
        table=Guest,
        name="p_phone",
        using=Guest.phone == pg.lit("123"),
        cmd=PolicyCmd.SELECT,
    )
    add_phone = pgm.AddColumn(
        table=Guest,
        column=pgm.ColumnSnapshot(name="phone", pg_type="text", nullable=True),
    )
    ordered_col_pol = pgm.order_ops_by_dependencies((pol_on_added, add_phone), schema="desk")
    assert ordered_col_pol == [add_phone, pol_on_added]


def test_all_29_table_scoped_ops_uniform_typed_parity() -> None:
    col_snap = pgm.ColumnSnapshot(name="extra_note", pg_type="text", nullable=True)
    fk_snap = pgm.FkSnapshot(
        name="fk_guest_dorm",
        columns=("dormitory_id",),
        ref_schema="core",
        ref_table="dormitory",
        ref_columns=("dormitory_id",),
    )
    chk_snap = pgm.CheckSnapshot(name="chk_guest_ok", expr_sql="guest_id > 0")
    uq_snap = pgm.UniqueSnapshot(name="uq_guest_email", columns=("email",))
    tc_snap = pgm.TemporalSnapshot(
        name="tc_guest_span", columns=("guest_id",), range_column="span", is_primary_key=False
    )
    idx_snap = pgm.IndexSnapshot(name="ix_guest_phone", columns=("phone",))

    pairs: tuple[tuple[pgm.MigrationOp, pgm.MigrationOp], ...] = (
        (pgm.DropTable(table=Guest), pgm.DropTable(table="desk.guest")),
        (
            pgm.RenameConstraint(table=Guest, old_name="c_old", new_name="c_new"),
            pgm.RenameConstraint(table="desk.guest", old_name="c_old", new_name="c_new"),
        ),
        (
            pgm.RenameIndex(table=Guest, old_name="ix_old", new_name="ix_new"),
            pgm.RenameIndex(table="desk.guest", old_name="ix_old", new_name="ix_new"),
        ),
        (
            pgm.RenameColumn(table=Guest, old_name=Guest.phone, new_name="mobile"),
            pgm.RenameColumn(table="desk.guest", old_name="phone", new_name="mobile"),
        ),
        (
            pgm.AddColumn(table=Guest, column=col_snap),
            pgm.AddColumn(table="desk.guest", column=col_snap),
        ),
        (
            pgm.DropColumn(table=Guest, column=Guest.phone),
            pgm.DropColumn(table="desk.guest", column="phone"),
        ),
        (
            pgm.AlterColumnType(
                table=Guest, column=Guest.phone, old_type="varchar(32)", new_type="text"
            ),
            pgm.AlterColumnType(
                table="desk.guest", column="phone", old_type="varchar(32)", new_type="text"
            ),
        ),
        (
            pgm.AlterColumnExpression(table=Guest, column=Guest.phone, new_expr="lower(email)"),
            pgm.AlterColumnExpression(table="desk.guest", column="phone", new_expr="lower(email)"),
        ),
        (
            pgm.SetColumnDefault(table=Guest, column=Guest.phone, default_sql="''"),
            pgm.SetColumnDefault(table="desk.guest", column="phone", default_sql="''"),
        ),
        (
            pgm.DropColumnDefault(table=Guest, column=Guest.phone),
            pgm.DropColumnDefault(table="desk.guest", column="phone"),
        ),
        (
            pgm.SetNotNull(table=Guest, column=Guest.phone),
            pgm.SetNotNull(table="desk.guest", column="phone"),
        ),
        (
            pgm.DropNotNull(table=Guest, column=Guest.phone),
            pgm.DropNotNull(table="desk.guest", column="phone"),
        ),
        (
            pgm.AddForeignKey(table=Guest, fk=fk_snap),
            pgm.AddForeignKey(table="desk.guest", fk=fk_snap),
        ),
        (
            pgm.AddCheck(table=Guest, check=chk_snap),
            pgm.AddCheck(table="desk.guest", check=chk_snap),
        ),
        (
            pgm.AddUnique(table=Guest, unique=uq_snap),
            pgm.AddUnique(table="desk.guest", unique=uq_snap),
        ),
        (
            pgm.AddPrimaryKey(table=Guest, name="pk_guest", columns=(Guest.guest_id,)),
            pgm.AddPrimaryKey(table="desk.guest", name="pk_guest", columns=("guest_id",)),
        ),
        (
            pgm.AddTemporalConstraint(table=Guest, temporal=tc_snap),
            pgm.AddTemporalConstraint(table="desk.guest", temporal=tc_snap),
        ),
        (
            pgm.DropConstraint(table=Guest, name="chk_guest_ok"),
            pgm.DropConstraint(table="desk.guest", name="chk_guest_ok"),
        ),
        (
            pgm.ValidateConstraint(table=Guest, name="chk_guest_ok"),
            pgm.ValidateConstraint(table="desk.guest", name="chk_guest_ok"),
        ),
        (
            pgm.AlterConstraintEnforced(table=Guest, name="chk_guest_ok", enforced=False),
            pgm.AlterConstraintEnforced(table="desk.guest", name="chk_guest_ok", enforced=False),
        ),
        (
            pgm.CreateIndex(table=Guest, index=idx_snap),
            pgm.CreateIndex(table="desk.guest", index=idx_snap),
        ),
        (
            pgm.DropIndex(table=Guest, name="ix_guest_phone"),
            pgm.DropIndex(table="desk.guest", name="ix_guest_phone"),
        ),
        (
            pgm.SyncTypeTable(
                table=RoomCategoryType,
                pk_column=RoomCategoryType.pk,
                pk_pg_type="integer",
                seeds=(("1", "bunk"),),
            ),
            pgm.SyncTypeTable(
                table="core.room_category_type",
                pk_column="room_category_type_id",
                pk_pg_type="integer",
                seeds=(("1", "bunk"),),
            ),
        ),
        (pgm.AnalyzeTable(table=Guest), pgm.AnalyzeTable(table="desk.guest")),
        (pgm.EnableRls(table=Guest), pgm.EnableRls(table="desk.guest")),
        (pgm.ForceRls(table=Guest), pgm.ForceRls(table="desk.guest")),
        (pgm.DisableRls(table=Guest), pgm.DisableRls(table="desk.guest")),
        (
            pgm.CreatePolicy(
                table=Guest, name="p_g", using=Guest.guest_id > 0, cmd=PolicyCmd.SELECT
            ),
            pgm.CreatePolicy(
                table="desk.guest", name="p_g", using=Guest.guest_id > 0, cmd="SELECT"
            ),
        ),
        (
            pgm.DropPolicy(table=Guest, name="p_g"),
            pgm.DropPolicy(table="desk.guest", name="p_g"),
        ),
    )
    assert len(pairs) == 29
    assert len({type(typed_op) for typed_op, _ in pairs}) == 29

    for typed_op, str_op in pairs:
        assert typed_op == str_op
        assert hash(typed_op) == hash(str_op)
        assert op_to_dict(typed_op) == op_to_dict(str_op)
        assert compute_checksum("20260601_aaaaaa", (typed_op,)) == compute_checksum(
            "20260601_aaaaaa", (str_op,)
        )


def test_column_ref_validation_and_table_ownership_checks() -> None:
    # Bare string table matching column owner works
    assert pgm.DropColumn(table="guest", column=Guest.phone).column == "phone"
    # Public / schema-less table matches both bare and public-qualified table strings
    assert (
        pgm.DropColumn(table=StageGuestFeed, column=StageGuestFeed.peanut_points).column
        == "peanut_points"
    )
    assert (
        pgm.DropColumn(table="public.stage_guest_feed", column=StageGuestFeed.peanut_points).column
        == "peanut_points"
    )

    # Mismatched table / schema raises SchemaLintError
    with pytest.raises(pg.SchemaLintError, match="does not belong to target table"):
        pgm.DropColumn(table=Room, column=Guest.phone)
    with pytest.raises(pg.SchemaLintError, match="does not belong to target table"):
        pgm.DropColumn(table="ops.guest", column=Guest.phone)
    with pytest.raises(pg.SchemaLintError, match="does not belong to target table"):
        pgm.DropColumn(table="room", column=Guest.phone)
    with pytest.raises(pg.SchemaLintError, match="does not belong to target table"):
        pgm.RenameColumn(table=Room, old_name=Guest.phone, new_name="mobile")
    with pytest.raises(pg.SchemaLintError, match="does not belong to target table"):
        pgm.AddPrimaryKey(table=Room, name="pk_bad", columns=(Guest.guest_id,))
    with pytest.raises(pg.SchemaLintError, match="does not belong to target table"):
        pgm.SyncTypeTable(
            table=RoomCategoryType,
            pk_column=Guest.guest_id,
            pk_pg_type="integer",
            seeds=(("1", "bunk"),),
        )

    # Non-ColBase / non-str column raises TypeError
    with pytest.raises(TypeError, match=r"Expected a pg\.Col or str"):
        pgm.DropColumn(table=Guest, column=123)  # ty: ignore[invalid-argument-type]

    # Abstract tables and invalid refs rejected across former string-only _TableOp subclasses too
    with pytest.raises(pg.SchemaLintError, match="abstract Table"):
        pgm.DropConstraint(table=SecurityDeskLog, name="ck_any")
    with pytest.raises(TypeError, match=r"Expected a pg\.Table or pg\.TypeTable subclass or str"):
        pgm.AnalyzeTable(table=pg.Table)


def test_create_policy_subquery_compilation_and_inspection() -> None:
    room_exists = pg.exists(
        pg.select(Room).where(
            Room.dormitory_id == Dormitory.dormitory_id,
            Room.max_guests >= 2,
        )
    )
    pol = pgm.CreatePolicy(
        table=Dormitory,
        name="dorm_has_large_room",
        using=room_exists,
        cmd=PolicyCmd.SELECT,
    )
    assert pol.using_sql == (
        "EXISTS (\n"
        "  SELECT 1\n"
        "  FROM ops.room\n"
        "  WHERE room.dormitory_id = dormitory.dormitory_id AND room.max_guests >= 2\n"
        ")"
    )
    assert room_exists._rust.policy_subqueries() == [
        ("ops", "room", ["dormitory_id", "max_guests"], True),
    ]

    # Strict DDL compilation still forbids subqueries
    with pytest.raises(ValueError, match="subqueries are not valid in DDL expressions"):
        room_exists._rust.to_ddl_sql()

    # NOT EXISTS, IN subquery, and scalar subquery all compile cleanly for policies
    not_ex = pg.not_exists(pg.select(Room).where(Room.dormitory_id == Dormitory.dormitory_id))
    assert not_ex._rust.to_policy_sql().startswith("NOT EXISTS (\n")

    in_sub = pg.in_subquery(
        Dormitory.dormitory_id,
        pg.select(Room).columns(Room.dormitory_id).where(Room.max_guests >= 4),
    )
    assert in_sub._rust.to_policy_sql() == (
        "dormitory_id IN (\n"
        "  SELECT room.dormitory_id\n"
        "  FROM ops.room\n"
        "  WHERE room.max_guests >= 4\n"
        ")"
    )
    assert in_sub._rust.policy_subqueries() == [("ops", "room", ["max_guests"], False)]

    scalar = Dormitory.region_id == pg.subquery(
        pg.select(Region).columns(Region.region_id).where(Region.code == "NORTH").limit(1)
    )
    assert scalar._rust.to_policy_sql() == (
        "region_id = (\n"
        "  SELECT region.region_id\n"
        "  FROM core.region\n"
        "  WHERE region.code = 'NORTH'\n"
        "  LIMIT 1\n"
        ")"
    )

    # Parameter slots are rejected both at top level and inside subqueries
    with pytest.raises(
        ValueError, match=r"parameter slots \(\$N\) are not valid in RLS policy expressions"
    ):
        (Dormitory.dormitory_id == pg.param("dorm_id", int))._rust.to_policy_sql()

    slot_in_sub = pg.exists(pg.select(Room).where(Room.max_guests >= pg.param("min_guests", int)))
    with pytest.raises(
        ValueError, match=r"parameter slots \(\$N\) are not valid in RLS policy expressions"
    ):
        slot_in_sub._rust.to_policy_sql()


def test_rust_compiled_ddl_rbac_role_and_privilege_statements() -> None:
    ddl_cls = pg._pgdorm.RustCompiledDdl

    assert ddl_cls.create_role("app_reader").sql == "CREATE ROLE app_reader NOLOGIN NOBYPASSRLS"
    assert ddl_cls.create_role("user").sql == 'CREATE ROLE "user" NOLOGIN NOBYPASSRLS'
    assert ddl_cls.grant_role("app_reader", "app_writer").sql == "GRANT app_reader TO app_writer"
    assert (
        ddl_cls.revoke_role("app_reader", "app_writer").sql == "REVOKE app_reader FROM app_writer"
    )
    assert (
        ddl_cls.grant_schema("core", "app_reader", ["usage", "CREATE"]).sql
        == "GRANT USAGE, CREATE ON SCHEMA core TO app_reader"
    )
    assert (
        ddl_cls.revoke_schema("public", "PUBLIC", ["CREATE"]).sql
        == "REVOKE CREATE ON SCHEMA public FROM PUBLIC"
    )
    assert (
        ddl_cls.grant_table("core", "room", "app_writer", ["SELECT", "INSERT", "UPDATE"]).sql
        == "GRANT SELECT, INSERT, UPDATE ON TABLE core.room TO app_writer"
    )
    assert (
        ddl_cls.revoke_table("core", "room", "PUBLIC", ["ALL"]).sql
        == "REVOKE ALL ON TABLE core.room FROM PUBLIC"
    )
    assert (
        ddl_cls.grant_schema_sequences("core", "app_writer", ["USAGE", "SELECT"]).sql
        == "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA core TO app_writer"
    )
    assert (
        ddl_cls.revoke_schema_sequences("core", "app_reader", ["UPDATE"]).sql
        == "REVOKE UPDATE ON ALL SEQUENCES IN SCHEMA core FROM app_reader"
    )
    assert (
        ddl_cls.alter_default_privileges("core", "app_reader", "TABLES", ["SELECT"]).sql
        == "ALTER DEFAULT PRIVILEGES IN SCHEMA core GRANT SELECT ON TABLES TO app_reader"
    )
    assert ddl_cls.alter_default_privileges(
        "core", "app_writer", "SEQUENCES", ["USAGE", "SELECT"], revoke=True
    ).sql == (
        "ALTER DEFAULT PRIVILEGES IN SCHEMA core REVOKE USAGE, SELECT ON SEQUENCES FROM app_writer"
    )

    with pytest.raises(ValueError, match="invalid schema privilege"):
        ddl_cls.grant_schema("core", "app_reader", ["SELECT"])
    with pytest.raises(ValueError, match="table privilege list must not be empty"):
        ddl_cls.grant_table("core", "room", "app_reader", [])
    with pytest.raises(ValueError, match="invalid sequences privilege"):
        ddl_cls.grant_schema_sequences("core", "app_reader", ["DELETE"])
    with pytest.raises(ValueError, match="invalid ALTER DEFAULT PRIVILEGES object_kind"):
        ddl_cls.alter_default_privileges("core", "app_reader", "FUNCTIONS", ["EXECUTE"])
    with pytest.raises(ValueError, match="pseudo-role PUBLIC"):
        ddl_cls.create_role("PUBLIC")

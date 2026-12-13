from pathlib import Path
from typing import Annotated

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._assimilate as pgm_assimilate
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Dormitory, Region, Room, RoomCategoryType
from tests.test_support.onboarding import load_sql_schema

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_multischema_sync_creates_schemas_and_stays_in_sync(pg_db: pg.Pool) -> None:
    # Dormitory tables span `core` (Region, RoomCategoryType, Dormitory) and `ops` (Room).
    tables: tuple[pg.AnyTable, ...] = (Region, RoomCategoryType, Dormitory, Room)
    await pg_db.drop_schema("ops", cascade=True)
    await pg_db.drop_schema("core", cascade=True)

    plan = await pgm.plan_migration(pg_db, tables, title="init_multischema")
    create_schemas = [op for op in plan.ops if isinstance(op, pgm.CreateSchema)]
    assert {op.schema for op in create_schemas} == {"core", "ops"}

    rec = await pgm.sync_schema(pg_db, tables, title="init_multischema")
    assert rec is not None

    replan = await pgm.plan_migration(pg_db, tables)
    assert replan.is_empty
    report = await pgm.check_drift(pg_db, tables=tables)
    assert report.in_sync

    # Multi-schema catalog introspection runs in O(1) fused flushes (<= 2 RTTs).
    async with pg_db.trace() as tr:
        snap = await pgm_catalog.introspect_schemas(
            pg_db, ("core", "ops"), type_tables=(RoomCategoryType,)
        )
    assert tr.rtts <= 2
    assert set(snap.schemas) == {"core", "ops"}
    assert {"core.region", "core.dormitory", "ops.room"} <= set(snap.tables)


async def test_closed_world_fk_closure_rejects_outward_and_inward_fks(
    pg_info: PgContainerInfo, pg_db: TestDB
) -> None:
    # `Room` (ops) has an FK to `Dormitory` (core).
    # Planning or syncing `Room` alone with managed schemas=("ops",) MUST reject outward FK.
    await pg_db.drop_schema("ops", cascade=True)
    await pg_db.drop_schema("core", cascade=True)

    with pytest.raises(pgm.MigrationError, match=r"OUTWARD.*core\.dormitory"):
        await pgm.plan_migration(pg_db, (Room,), schemas=("ops",), title="outward_fk_rejected")

    # Even once `core.dormitory` exists in PostgreSQL, outward FK across managed boundary is
    # strictly rejected with zero waiver!
    await pgm.sync_schema(
        pg_db,
        (Region, RoomCategoryType, Dormitory),
        title="setup_core",
        policy=pgm.MigrationPolicy(schemas=("core",)),
    )
    with pytest.raises(pgm.MigrationError, match=r"OUTWARD.*core\.dormitory"):
        await pgm.plan_migration(pg_db, (Room,), schemas=("ops",), title="outward_fk_still_blocked")
    with pytest.raises(pgm.MigrationError, match=r"OUTWARD.*core\.dormitory"):
        await pgm.sync_schema(
            pg_db,
            (Room,),
            title="outward_sync_blocked",
            policy=pgm.MigrationPolicy(schemas=("ops",)),
        )

    # Now create an inward FK from an unmanaged schema (`ops.room`) pointing into `core.dormitory`.
    await pgm.sync_schema(
        pg_db,
        (Region, RoomCategoryType, Dormitory, Room),
        title="both",
        allow_drift=True,
        policy=pgm.MigrationPolicy(schemas=("core", "ops")),
    )
    # Both desired and live DB report the same outward FK; deduplication keeps a single entry.
    with pytest.raises(pgm.MigrationError, match=r"OUTWARD.*core\.dormitory"):
        await pgm.plan_migration(pg_db, (Room,), schemas=("ops",), title="dup_outward")

    # Managing only `core` now sees an INWARD FK from unmanaged `ops.room` -> `core.dormitory`.
    with pytest.raises(pgm.MigrationError, match=r"INWARD.*ops\.room.*core\.dormitory"):
        await pgm.plan_migration(
            pg_db, (Region, RoomCategoryType, Dormitory), schemas=("core",), title="inward_blocked"
        )
    with pytest.raises(pgm.MigrationError, match=r"INWARD.*ops\.room.*core\.dormitory"):
        await pgm.upgrade_schema(
            pg_db, (), schema="core", policy=pgm.MigrationPolicy(schemas=("core",))
        )

    # `audit_schema` also flags both inward and outward FKs as BLOCKER findings (migratable=False).
    audit_in = await pgm.audit_schema(pg_db, schema="core", schemas=("core",))
    assert not audit_in.migratable
    assert any(f.code == "CROSS_SCHEMA_FK_INWARD" for f in audit_in.blockers)

    audit_out = await pgm.audit_schema(pg_db, schema="ops", schemas=("ops",))
    assert not audit_out.migratable
    assert any(f.code == "CROSS_SCHEMA_FK_OUTWARD" for f in audit_out.blockers)


async def test_pg_depend_extension_filtering_excludes_extension_objects(
    pg_info: PgContainerInfo, pg_db: TestDB
) -> None:
    schema = pg_db.schema
    load_sql_schema(pg_db, pg_info, f'CREATE EXTENSION IF NOT EXISTS btree_gist SCHEMA "{schema}"')
    report = await pgm.audit_schema(pg_db, schema=schema, include_definitions=False)
    # btree_gist installs dozens of operator-class functions; pg_depend filtering excludes all.
    assert report.extras.routines == ()
    assert "btree_gist" in report.extras.extensions


async def test_non_public_enum_qualified_and_assimilate_enums(
    pg_info: PgContainerInfo, pg_db: TestDB
) -> None:
    schema = pg_db.schema
    load_sql_schema(
        pg_db,
        pg_info,
        f"CREATE TYPE \"{schema}\".stay_state AS ENUM ('draft', 'active');\n"
        f'CREATE TABLE "{schema}".stay_note ('
        f"  stay_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,"
        f'  state "{schema}".stay_state NOT NULL'
        f");",
    )
    snap = await pgm.introspect_schema(pg_db, schema)
    col = snap.tables["stay_note"].column_map()["state"]
    assert col.pg_type == f"{schema}.stay_state"

    scaf = await pgm.scaffold_from_db(pg_db, schema=schema, assimilate_enums=True)
    assert "class StayStateType(pg.TypeTable" in scaf.code
    assert f"'{schema}.stay_state'" in scaf.code or "stay_state" in scaf.code

    # Diffing against a CustomType with the qualified name produces zero no-op ALTER COLUMN TYPE.
    _ = Annotated[str, pg.CustomType(pg_type=f"{schema}.stay_state")]
    des = pgm.SchemaSnapshot(
        schema=schema,
        tables={
            "stay_note": pgm.TableSnapshot(
                name="stay_note",
                schema=schema,
                columns=(
                    pgm.ColumnSnapshot(
                        name="stay_note_id",
                        pg_type="bigint",
                        nullable=False,
                        primary_key=True,
                        identity=True,
                    ),
                    pgm.ColumnSnapshot(
                        name="state",
                        pg_type=f"{schema}.stay_state",
                        nullable=False,
                    ),
                ),
                primary_key_columns=("stay_note_id",),
            )
        },
    )
    ops = pgm.diff_snapshots(snap, des)
    assert not any(isinstance(op, pgm.AlterColumnType) for op in ops)


async def test_scaffold_object_recovery_overloaded_routines_and_pg_depend_extensions(
    pg_info: PgContainerInfo, pg_db: TestDB, tmp_path: Path
) -> None:
    schema = pg_db.schema
    load_sql_schema(
        pg_db,
        pg_info,
        f'CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA "{schema}";\n'
        f'CREATE TABLE "{schema}".note (\n'
        "  note_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,\n"
        "  body TEXT NOT NULL\n"
        ");\n"
        f'CREATE INDEX ix_note_body_trgm ON "{schema}".note '
        f'USING gin (body "{schema}".gin_trgm_ops);\n'
        f'CREATE OR REPLACE FUNCTION "{schema}".fmt(x integer) RETURNS text '
        "LANGUAGE sql AS $$ SELECT x::text $$;\n"
        f'CREATE OR REPLACE FUNCTION "{schema}".fmt(x text) RETURNS text '
        "LANGUAGE sql AS $$ SELECT x $$;\n"
        f'CREATE OR REPLACE VIEW "{schema}".v_note AS '
        f'SELECT note_id, body FROM "{schema}".note;\n'
        f'CREATE MATERIALIZED VIEW "{schema}".mv_note AS '
        f'SELECT count(*) AS n FROM "{schema}".note;\n'
        f'CREATE OR REPLACE FUNCTION "{schema}".touch_note() RETURNS trigger '
        "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$;\n"
        f'CREATE TRIGGER trg_touch BEFORE INSERT ON "{schema}".note '
        f'FOR EACH ROW EXECUTE FUNCTION "{schema}".touch_note();',
    )
    scaf = await pgm.scaffold_from_db(
        pg_db, schema=schema, options=pgm.ScaffoldOptions(migrations_dir=tmp_path)
    )
    assert "pg_trgm" in scaf.extensions
    assert "extensions=('pg_trgm',)" in scaf.code
    # 3 user functions (2 overloaded fmt + touch_note), 2 views, 1 trigger = 6 files.
    fn_files = [p for p in scaf.recovered_objects if p.parent.name == "functions"]
    view_files = [p for p in scaf.recovered_objects if p.parent.name == "views"]
    trg_files = [p for p in scaf.recovered_objects if p.parent.name == "triggers"]
    assert len(fn_files) == 3
    assert len([p for p in fn_files if p.name.startswith("fmt__")]) == 2
    assert len(view_files) == 2
    assert len(trg_files) == 1


async def test_snapshot_hash_verification_and_blue_green_rolling_deploy(pg_db: TestDB) -> None:
    schema = pg_db.schema
    live0 = await pgm.introspect_schema(pg_db, schema)
    m1 = pgm.Migration(
        version=pgm.new_migration_version(),
        title="first_noop",
        ops=(),
        before_snapshot_hash=live0.canonical_hash(),
        after_snapshot_hash=live0.canonical_hash(),
    )
    applied1 = await pgm.upgrade_schema(
        pg_db, [m1], schema=schema, policy=pgm.MigrationPolicy(schemas=(schema,))
    )
    assert len(applied1) == 1
    assert applied1[0].before_snapshot_hash is None or isinstance(
        applied1[0].before_snapshot_hash, str
    )
    assert applied1[0].after_snapshot_hash == live0.canonical_hash()

    # A migration with a wrong before_snapshot_hash MUST fail with DriftError.
    m_bad = pgm.Migration(
        version=pgm.new_migration_version(),
        title="bad_before_hash",
        ops=(),
        before_snapshot_hash="0" * 64,
    )
    with pytest.raises(pgm.DriftError, match="Snapshot hash mismatch"):
        await pgm.upgrade_schema(
            pg_db, [m1, m_bad], schema=schema, policy=pgm.MigrationPolicy(schemas=(schema,))
        )

    # Apply m2, then simulate an older container with only [m1] using allow_newer_migrations=True.
    m2 = pgm.Migration(
        version=pgm.new_migration_version(),
        title="second_noop",
        ops=(),
        before_snapshot_hash=live0.canonical_hash(),
        after_snapshot_hash=live0.canonical_hash(),
    )
    applied2 = await pgm.upgrade_schema(
        pg_db, [m1, m2], schema=schema, policy=pgm.MigrationPolicy(schemas=(schema,))
    )
    assert len(applied2) == 1

    with pytest.raises(pgm.HistoryDivergenceError):
        await pgm.upgrade_schema(
            pg_db, [m1], schema=schema, policy=pgm.MigrationPolicy(schemas=(schema,))
        )
    assert (
        await pgm.upgrade_schema(
            pg_db,
            [m1],
            schema=schema,
            policy=pgm.MigrationPolicy(schemas=(schema,), allow_newer_migrations=True),
        )
        == []
    )


async def test_empty_schemas_external_fk_validation_and_op_fk_closure(pg_db: TestDB) -> None:
    assert await pgm_assimilate.discover_required_extensions(pg_db, ()) == ()
    assert await pgm_catalog.find_live_cross_boundary_fks(pg_db, ()) == ()

    # Snapshot with only internal/self FKs has zero external FKs to verify.
    await pgm_catalog.validate_external_fks(pg_db, pgm.snapshot_from_tables(Region, schema="core"))

    # External FK targeting a missing table or non-table view fails cleanly.
    await pg_db.drop_schema("ops", cascade=True)
    await pg_db.drop_schema("core", cascade=True)
    room_snap = pgm.snapshot_from_tables(Room, schema="ops")
    with pytest.raises(pgm.MigrationError, match=r"references missing table core\."):
        await pgm_catalog.validate_external_fks(pg_db, room_snap)

    await pgm.apply_ddl(
        pg_db,
        pgm.CreateSchema(schema="core"),
        pgm.CreateOrReplaceView(
            schema="core",
            name="dormitory",
            definition="SELECT 1::bigint AS dormitory_id",
        ),
        schema="core",
    )
    with pytest.raises(pgm.MigrationError, match=r"references missing table core\."):
        await pgm_catalog.validate_external_fks(pg_db, room_snap)
    await pg_db.drop_schema("core", cascade=True)

    await pgm.sync_schema(
        pg_db,
        (Region, RoomCategoryType, Dormitory),
        title="setup_core_ext_fk",
        policy=pgm.MigrationPolicy(schemas=("core",)),
    )
    # A dropped column on the external target table is ignored during validation and introspection.
    await pgm.apply_ddl(
        pg_db,
        pgm.AddColumn(
            table="dormitory",
            column=pgm.ColumnSnapshot(name="dropped_note", pg_type="text", nullable=True),
        ),
        pgm.DropColumn(table="dormitory", column="dropped_note"),
        schema="core",
    )
    await pgm_catalog.validate_external_fks(pg_db, room_snap)

    # Op-level FK closure rejects AddForeignKey pointing outside managed schemas.
    fk_out = next(fk for fk in room_snap.tables["room"].foreign_keys if fk.ref_table == "dormitory")
    m_outward_fk = pgm.Migration(
        version=pgm.new_migration_version(),
        title="add_outward_fk",
        ops=(pgm.AddForeignKey(table="room", fk=fk_out),),
    )
    with pytest.raises(pgm.MigrationError, match=r"OUTWARD.*core\.dormitory"):
        await pgm.upgrade_schema(
            pg_db, [m_outward_fk], schema="ops", policy=pgm.MigrationPolicy(schemas=("ops",))
        )

    # Introspecting `ops` resolves external FK columns on `core.dormitory` past dropped columns.
    await pg_db.create_schema("ops", if_not_exists=True)
    await pg_db.create_all(Room)
    ops_snap = await pgm.introspect_schema(pg_db, "ops")
    assert any(fk.ref_table == "dormitory" for fk in ops_snap.tables["room"].foreign_keys)


async def test_drift_without_tables_and_adopt_apply_cli(pg_db: TestDB, tmp_path: Path) -> None:
    import sys

    schema = pg_db.schema
    # Apply a single-table sync, then check_drift with tables=() and schemas=None.
    await pgm.sync_schema(pg_db, (Region,), schema=schema, title="init_region_drift")
    drift = await pgm.check_drift(pg_db, schema=schema)
    assert drift.in_sync

    # Scaffold into a directory path (trailing slash) creates the dir and writes models.py.
    out_dir = tmp_path / "scaffold_dir"
    rc_scaf = await pgm.run_cli(
        ["adopt", "scaffold", "--out", f"{out_dir}/", "--dsn", pg_db.dsn, "--schema", schema]
    )
    assert rc_scaf == 0
    assert (out_dir / "models.py").is_file()

    # Run adopt-apply via public CLI (both non-empty adoption and already-adopted empty plan).
    await pg_db.drop_schema("core", cascade=True)
    await pg_db.create_schema("core")
    mod_file = tmp_path / "adopt_cli_app.py"
    mod_file.write_text(
        "import pgdorm.migrate as pgm\n"
        "from tests.test_support.dorm import Region, RoomCategoryType\n"
        "APP = pgm.MigrationApp(\n"
        "    tables=(Region, RoomCategoryType), schema='core', schemas=('core',)\n"
        ")\n"
        "ADOPTION = pgm.AdoptionMap()\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        base_args = [
            "adopt",
            "apply",
            "--adoption",
            "adopt_cli_app:ADOPTION",
            "--title",
            "adopt_cat",
            "--dsn",
            pg_db.dsn,
            "--app",
            "adopt_cli_app:APP",
            "--schema",
            "core",
        ]
        assert await pgm.run_cli(base_args) == 0
        assert await pgm.run_cli(base_args) == 0
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("adopt_cli_app", None)


async def test_introspect_schema_excludes_user_defined_aggregates(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """User-defined SQL aggregates (`prokind = 'a'`) must be skipped before `pg_get_functiondef`."""
    schema = pg_db.schema
    load_sql_schema(
        pg_db,
        pg_info,
        f'CREATE AGGREGATE "{schema}".sum_ints(integer) '
        "(SFUNC = int4pl, STYPE = integer, INITCOND = '0');",
    )
    snap = await pgm.introspect_schema(pg_db, schema)
    assert all(fn.name != "sum_ints" for fn in snap.functions)

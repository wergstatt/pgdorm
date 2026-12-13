import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Dormitory, Region
from tests.test_support.onboarding import load_sql_schema
from tests.test_support.sql import clean_sql


@pytest.mark.integration
async def test_legacy_fks_never_silently_dropped_under_default_flags(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """V2 & V10: FK cycles, SET DEFAULT, and partitioned-target FKs are never silently dropped."""
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE TABLE store (store_id bigint PRIMARY KEY, manager_staff_id bigint);
            CREATE TABLE staff (
                staff_id bigint PRIMARY KEY,
                store_id bigint NOT NULL REFERENCES store(store_id)
            );
            CREATE INDEX ON staff(store_id);
            ALTER TABLE store
                ADD CONSTRAINT store_manager_fk
                FOREIGN KEY (manager_staff_id) REFERENCES staff(staff_id)
                DEFERRABLE INITIALLY DEFERRED;
            CREATE INDEX ON store(manager_staff_id);
            CREATE TABLE memo (
                memo_id bigint PRIMARY KEY,
                staff_id bigint NOT NULL DEFAULT 0 REFERENCES staff(staff_id) ON DELETE SET DEFAULT
            );
            CREATE INDEX ON memo(staff_id);
            CREATE TABLE event (
                event_id bigint NOT NULL,
                created date NOT NULL,
                PRIMARY KEY (event_id, created)
            ) PARTITION BY RANGE (created);
            CREATE TABLE event_2026 PARTITION OF event
                FOR VALUES FROM ('2026-01-01') TO ('2027-01-01');
            CREATE TABLE event_note (
                event_note_id bigint PRIMARY KEY,
                event_id bigint NOT NULL,
                created date NOT NULL,
                FOREIGN KEY (event_id, created) REFERENCES event(event_id, created)
            );
            CREATE INDEX ON event_note(event_id, created);
            """
        ),
    )

    live_before = await pgm.introspect_schema(pg_db, pg_db.schema)
    # Partition-clone FKs (conparentid != 0) must not pollute event_note's FK list (V10).
    assert len(live_before.tables["event_note"].foreign_keys) == 1

    # Assimilate scaffold preserves cycle FK, SET DEFAULT FK, and partitioned-target FK cleanly.
    scaf = await pgm.scaffold_from_db(pg_db, schema=pg_db.schema)
    ns: dict[str, object] = {}
    exec(compile(scaf.code, "<legacy-fk-assimilate>", "exec"), ns)
    app = ns["APP"]
    assert isinstance(app, pgm.MigrationApp)
    pg.Registry(*app.tables).freeze()

    plan = await pgm.plan_migration(pg_db, app.tables, schema=pg_db.schema)
    assert not any(isinstance(op, pgm.DropConstraint) for op in plan.ops), (
        f"Expected 0 dropped FKs, got: {plan.ops}"
    )

    # Explicitly dropping an FK under default flags MUST be blocked by UnsafeMigrationError (V2).
    drop_fk_mig = pgm.Migration(
        version=pgm.new_migration_version(),
        title="drop_fk",
        ops=(
            pgm.DropConstraint(
                table="memo", name="memo_staff_id_fkey", constraint_kind=pgm.enums.ConstraintKind.FK
            ),
        ),
    )
    with pytest.raises(pgm.UnsafeMigrationError) as exc_info:
        await pgm.upgrade_schema(pg_db, (drop_fk_mig,), schema=pg_db.schema)
    assert any(h.code == "drop_constraint" for h in exc_info.value.hazards)


@pytest.mark.integration
async def test_identity_add_on_existing_table_raises_hazard(
    pg_db: TestDB,
) -> None:
    """V14: adding an IDENTITY column to an existing table triggers a BREAKING rewrite hazard."""

    raw_log = pgm.TableSnapshot(
        name="raw_log",
        columns=(pgm.ColumnSnapshot(name="payload", pg_type="text", nullable=False),),
    )
    await pgm.apply_ddl(pg_db, pgm.CreateTable(table=raw_log), schema=pg_db.schema)

    add_id_mig = pgm.Migration(
        version=pgm.new_migration_version(),
        title="add_id",
        ops=(
            pgm.AddColumn(
                table="raw_log",
                column=pgm.ColumnSnapshot(
                    name="raw_log_id",
                    pg_type="bigint",
                    nullable=False,
                    primary_key=True,
                    identity=True,
                ),
            ),
        ),
    )
    with pytest.raises(pgm.UnsafeMigrationError) as exc_info:
        await pgm.upgrade_schema(pg_db, (add_id_mig,), schema=pg_db.schema)
    assert any(h.code == "add_identity_column_rewrite" for h in exc_info.value.hazards)


@pytest.mark.integration
async def test_upgrade_schema_transactional_atomicity_with_interleaved_cic(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """V4: transactional DDL executes in ONE atomic tx before CIC; late failures roll back all."""
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE TABLE orders (order_id bigint PRIMARY KEY, code text NOT NULL);
            CREATE TABLE customer (customer_id bigint PRIMARY KEY, email text NOT NULL);
            """
        ),
    )
    # Interleave a CONCURRENTLY index between a rename and a failing DDL op.
    failing_mig = pgm.Migration(
        version=pgm.new_migration_version(),
        title="atomic_rollback",
        ops=(
            pgm.RenameTable(old_name="orders", new_name="order_renamed"),
            pgm.CreateIndex(
                table="customer",
                index=pgm.IndexSnapshot(name="idx_customer_email", columns=("email",)),
            ),
            # Deliberately invalid column target so Phase 2 fails after the rename!
            pgm.RenameColumn(table="customer", old_name="does_not_exist", new_name="boom"),
        ),
    )
    with pytest.raises(pg.PostgresError):
        await pgm.upgrade_schema(
            pg_db,
            (failing_mig,),
            schema=pg_db.schema,
            allow_breaking=True,
            policy=pgm.MigrationPolicy(online=True),
        )

    # Atomic rollback: `orders` MUST keep its original name and CIC must not have run.
    live_after = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert "orders" in live_after.tables
    assert "order_renamed" not in live_after.tables
    assert not any(i.name == "idx_customer_email" for i in live_after.tables["customer"].indexes)


@pytest.mark.integration
async def test_schema_override_partitioned_unique_and_pk_drift(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Verify explicit `schema=`, partitioned `AddUnique`, and out-of-band PK drift detection."""

    # Explicit schema="core" is honored when compiling CreateTable.
    plan_core = await pgm.plan_migration(pg_db, (Region, Dormitory), schema=pg_db.schema)
    assert any(s.sql and "core.dormitory" in s.sql for s in plan_core.steps)

    # Adding pg.Unique to an existing partitioned table succeeds (no CONCURRENTLY 0A000).
    def _reading_v1() -> type[pg.Table]:
        class Reading(pg.Table, schema="public"):
            reading_id: pg.Col[int] = pg.col(default=pg.identity())
            day: pg.Col[str] = pg.col()
            sensor: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.PrimaryKey(cls.reading_id, cls.day),
                    pg.PartitionBy.range(cls.day),
                )

        return Reading

    def _reading_v2() -> type[pg.Table]:
        class Reading(pg.Table, schema="public"):
            reading_id: pg.Col[int] = pg.col(default=pg.identity())
            day: pg.Col[str] = pg.col()
            sensor: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.PrimaryKey(cls.reading_id, cls.day),
                    pg.Unique(cls.sensor, cls.day),
                    pg.PartitionBy.range(cls.day),
                )

        return Reading

    reading_v2 = _reading_v2()
    await pgm.sync_schema(pg_db, (_reading_v1(),), title="init_reading", schema=pg_db.schema)
    rec_uq = await pgm.sync_schema(
        pg_db, (reading_v2,), title="add_reading_uq", schema=pg_db.schema
    )
    assert rec_uq is not None

    # Out-of-band PK change is detected by both plan_migration and check_drift.
    await pgm.sync_schema(
        pg_db, (reading_v2, Region), title="add_region", schema=pg_db.schema, allow_drift=True
    )
    region_pk = (
        pgm.snapshot_from_tables(Region, schema=pg_db.schema).tables["region"].primary_key_name
    )
    assert region_pk is not None
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            f"""
            ALTER TABLE core.region DROP CONSTRAINT {region_pk} CASCADE;
            ALTER TABLE core.region ADD CONSTRAINT {region_pk} PRIMARY KEY (code);
            """
        ),
    )
    drift = await pgm.check_drift(pg_db, schema=pg_db.schema, tables=(reading_v2, Region))
    assert not drift.in_sync
    assert any(item.table == "region" for item in drift.items)
    pk_plan = await pgm.plan_migration(pg_db, (reading_v2, Region), schema=pg_db.schema)
    assert any(
        isinstance(op, pgm.AddPrimaryKey) and op.columns == ("region_id",) for op in pk_plan.ops
    )

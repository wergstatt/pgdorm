import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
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

    live_before = await pgdm.introspect_schema(pg_db, pg_db.schema)
    # Partition-clone FKs (conparentid != 0) must not pollute event_note's FK list (V10).
    assert len(live_before.tables["event_note"].foreign_keys) == 1

    # Explicitly dropping an FK under default flags MUST be blocked by UnsafeMigrationError (V2).
    drop_fk_mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="drop_fk",
        ops=(
            pgdm.DropConstraint(
                table="memo",
                name="memo_staff_id_fkey",
                constraint_kind=pgdm.enums.ConstraintKind.FK,
            ),
        ),
    )
    with pytest.raises(pgdm.UnsafeMigrationError) as exc_info:
        await pgdm.upgrade_schema(pg_db, (drop_fk_mig,), schema=pg_db.schema)
    assert any(h.code == "drop_constraint" for h in exc_info.value.hazards)


@pytest.mark.integration
async def test_identity_add_on_existing_table_raises_hazard(
    pg_db: TestDB,
) -> None:
    """V14: adding an IDENTITY column to an existing table triggers a BREAKING rewrite hazard."""

    raw_log = pgdm.TableSnapshot(
        name="raw_log",
        columns=(pgdm.ColumnSnapshot(name="payload", pg_type="text", nullable=False),),
    )
    await pgdm.apply_ddl(pg_db, pgdm.CreateTable(table=raw_log), schema=pg_db.schema)

    add_id_mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_id",
        ops=(
            pgdm.AddColumn(
                table="raw_log",
                column=pgdm.ColumnSnapshot(
                    name="raw_log_id",
                    pg_type="bigint",
                    nullable=False,
                    primary_key=True,
                    identity=True,
                ),
            ),
        ),
    )
    with pytest.raises(pgdm.UnsafeMigrationError) as exc_info:
        await pgdm.upgrade_schema(pg_db, (add_id_mig,), schema=pg_db.schema)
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
    failing_mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="atomic_rollback",
        ops=(
            pgdm.RenameTable(old_name="orders", new_name="order_renamed"),
            pgdm.CreateIndex(
                table="customer",
                index=pgdm.IndexSnapshot(name="idx_customer_email", columns=("email",)),
            ),
            # Deliberately invalid column target (non-barrier transactional op) so atomic tx fails!
            pgdm.SetColumnDefault(table="customer", column="does_not_exist", default_sql="'boom'"),
        ),
    )
    with pytest.raises(pgd.errors.PostgresError):
        await pgdm.upgrade_schema(
            pg_db,
            (failing_mig,),
            schema=pg_db.schema,
            policy=pgdm.MigrationPolicy(online=True, allow_breaking=True),
        )

    # Atomic rollback: `orders` MUST keep its original name and CIC must not have run.
    live_after = await pgdm.introspect_schema(pg_db, pg_db.schema)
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
    assert pg_db.schema is not None
    plan_core = await pgdm.plan_migration(pg_db, (Region, Dormitory), schema=pg_db.schema)
    assert any(s.sql and "core.dormitory" in s.sql for s in plan_core.steps)

    # Adding pg.Unique to an existing partitioned table succeeds (no CONCURRENTLY 0A000).
    def _reading_v1() -> type[pgd.Table]:
        class Reading(pgd.Table, schema="public"):
            reading_id: pgd.Col[int] = pgd.pk()
            day: pgd.Col[str] = pgd.partition_key()
            sensor: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.PartitionBy.range(cls.day),)

        return Reading

    def _reading_v2() -> type[pgd.Table]:
        class Reading(pgd.Table, schema="public"):
            reading_id: pgd.Col[int] = pgd.pk()
            day: pgd.Col[str] = pgd.partition_key()
            sensor: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.Unique(cls.sensor, cls.day),
                    pgd.PartitionBy.range(cls.day),
                )

        return Reading

    reading_v2 = _reading_v2()
    await pgdm.sync_schema(pg_db, (_reading_v1(),), title="init_reading", schema=pg_db.schema)
    rec_uq = await pgdm.sync_schema(
        pg_db, (reading_v2,), title="add_reading_uq", schema=pg_db.schema
    )
    assert rec_uq is not None

    # Out-of-band PK change is detected by both plan_migration and check_drift.
    await pgdm.sync_schema(
        pg_db,
        (reading_v2, Region),
        title="add_region",
        schema=pg_db.schema,
        policy=pgdm.MigrationPolicy(allow_drift=True),
    )
    region_pk = (
        pgdm.snapshot_from_tables(Region, schema=pg_db.schema).tables["region"].primary_key_name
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
    drift = await pgdm.check_drift(pg_db, schema=pg_db.schema, tables=(reading_v2, Region))
    assert not drift.in_sync
    assert any(item.table == "region" for item in drift.items)
    pk_plan = await pgdm.plan_migration(pg_db, (reading_v2, Region), schema=pg_db.schema)
    assert any(
        isinstance(op, pgdm.AddPrimaryKey) and op.columns == ("region_id",) for op in pk_plan.ops
    )

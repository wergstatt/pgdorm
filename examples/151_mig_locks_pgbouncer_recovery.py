# Self-healing invalid index / unvalidated constraint recovery and PgBouncer-safe lease locks.

import asyncio
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pgdorm as pg
import pgdorm.migrate as pgm
from _variants import replace_tables
from schema import (
    DATABASE_URL,
    Booking,
    BookingChannel,
    BookingChannelType,
    BookingStatus,
    BookingStatusType,
    Country,
    Dormitory,
    Email,
    Guest,
    LoyaltyTier,
    LoyaltyTierType,
    Region,
    Species,
    SpeciesType,
    StayPreferences,
)

SCHEMA = "ex_mig_locks_pgbouncer_recovery"

V1_TABLES: tuple[type[pg.Table], ...] = (
    Region,
    SpeciesType,
    LoyaltyTierType,
    BookingStatusType,
    BookingChannelType,
    Dormitory,
    Guest,
    Booking,
)


class V2:
    class Guest(pg.Table):
        guest_id: pg.Col[int] = pg.pk(default=pg.identity())
        public_id: pg.Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
        email: pg.Col[Email] = pg.col(unique=True)
        first_name: pg.Col[str]
        last_name: pg.Col[str]
        full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species: pg.Col[Species] = pg.fk(SpeciesType, default=Species.SAVANNA)
        phone: pg.Col[str]
        country: pg.Col[Country | None] = pg.col(default=None)
        birth_date: pg.Col[date | None] = pg.col(default=None)
        loyalty_tier: pg.Col[LoyaltyTier] = pg.fk(LoyaltyTierType, default=LoyaltyTier.CALF)
        peanut_points: pg.Col[int] = pg.col(default=0)
        preferences: pg.Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
        marketing_opt_in: pg.Col[bool] = pg.col(default=False)
        created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Index(cls.last_name, cls.guest_id),)


class V3:
    class Booking(pg.Table):
        booking_id: pg.Col[int] = pg.pk(default=pg.identity())
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        primary_guest_id: pg.Col[int] = pg.fk(V2.Guest)
        status: pg.Col[BookingStatus] = pg.fk(BookingStatusType, default=BookingStatus.CONFIRMED)
        channel: pg.Col[BookingChannel] = pg.fk(BookingChannelType, default=BookingChannel.DIRECT)
        stay: pg.Col[pg.Range[date]]
        reference_code: pg.Col[str] = pg.col(unique=True)
        confirmation_note: pg.Col[str | None] = pg.col(default=None)
        created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)


V2_TABLES = replace_tables(V1_TABLES, V2.Guest)
V3_TABLES = replace_tables(V2_TABLES, V3.Booking)


async def recover_invalid_index_and_constraint(pool: pg.Pool) -> None:
    await pgm.sync_schema(pool, V1_TABLES, version="0001_init", name="init_bookings")
    (dorm_id,) = await pool.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS-01",
                name="Tagus House",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory.dormitory_id)
    )
    (guest_id,) = await pool.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                phone="+26771555010",
            )
        )
        .returning(Guest.guest_id)
    )
    await pool.execute(
        pg.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm_id,
                    primary_guest_id=guest_id,
                    stay=pg.Range(lower=date(2026, 6, 1), upper=date(2026, 6, 4)),
                    reference_code="BK-1001",
                ),
                Booking(
                    dormitory_id=dorm_id,
                    primary_guest_id=guest_id,
                    stay=pg.Range(lower=date(2026, 6, 5), upper=date(2026, 6, 8)),
                    reference_code="BK-1002",
                ),
            ],
        )
    )

    # Simulate an interrupted CREATE UNIQUE INDEX CONCURRENTLY (leaves indisvalid = false).
    try:
        await pgm.apply_ddl(
            pool,
            pgm.create_index(
                Booking,
                Booking.primary_guest_id,
                name="idx_booking_guest_bad",
                unique=True,
            ),
            online=True,
        )
    except pg.UniqueViolationError:
        print("concurrent index failed on duplicate rows (left INVALID)")
        # => concurrent index failed on duplicate rows (left INVALID)

    # Simulate a crash right after step 0 of NOT NULL NOT VALID (leaves convalidated = false).
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    nn_plan = pgm.compile_plan(
        [pgm.set_not_null(Guest.phone, constraint_name="guest_phone_not_null")],
        schema=schema_name,
        online=True,
    )
    await pgm.execute_step(pool, nn_plan.steps[0])

    # check_drift() detects BOTH broken catalog artifacts immediately!
    drift = await pgm.check_drift(pool, tables=V1_TABLES)
    print(f"invalid_indexes={drift.invalid_indexes}")
    # => invalid_indexes=(('booking', 'idx_booking_guest_bad'),)
    print(f"unvalidated_constraints={drift.unvalidated_constraints}")
    # => unvalidated_constraints=(('guest', 'guest_phone_not_null'),)

    # Plan + sync: pgdorm drops the invalid index and validates NOT NULL automatically!
    plan = await pgm.plan_migration(pool, V2_TABLES, version="0002_recover", name="recover")
    print(f"recovery ops: {[op.op_kind for op in plan.ops]}")
    # => recovery ops: ['drop_index', 'validate_constraint']

    await pgm.sync_schema(pool, V2_TABLES, version="0002_recover", name="recover", allow_drift=True)
    clean = await pgm.check_drift(pool, tables=V2_TABLES)
    print(f"recovered in_sync={clean.in_sync} invalid={clean.invalid_indexes}")
    # => recovered in_sync=True invalid=()


async def pgbouncer_lease_lock_and_reclaim(pool: pg.Pool) -> None:
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)

    # Another runner behind PgBouncer holds an active RUNNING lease in _pgdorm.migration.
    await pool.execute(
        pg.insert(pgm.MigrationRecord).values(
            pgm.MigrationRecord(
                target_schema=schema_name,
                version="0003_active_lease",
                name="other_runner",
                migration_mode_id=pgm.MigrationModeEnum.SYNC,
                migration_status_id=pgm.MigrationStatusEnum.RUNNING,
                checksum="lease-demo",
                ops_json=[],
                schema_snapshot={},
                locked_by="porto-pod-2:412",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    try:
        await pgm.sync_schema(pool, V3_TABLES, version="0003_contend")
    except pgm.MigrationLockError:
        print("blocked by active PgBouncer-safe lease: MigrationLockError")
        # => blocked by active PgBouncer-safe lease: MigrationLockError

    # Once the crashed runner's lease expires, sync_schema reclaims it and completes cleanly!
    await pool.execute(
        pg.update(pgm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pgm.MigrationRecord.target_schema == schema_name)
            & (pgm.MigrationRecord.version == "0003_active_lease")
        )
    )
    rec = await pgm.sync_schema(
        pool, V3_TABLES, version="0003_reclaimed", name="add_confirmation_note"
    )
    assert rec is not None
    print(f"lease reclaimed -> {rec.version} status={rec.migration_status_id.name}")
    # => lease reclaimed -> 0003_reclaimed status=APPLIED


async def run(pool: pg.Pool) -> None:
    await recover_invalid_index_and_constraint(pool)
    await pgbouncer_lease_lock_and_reclaim(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

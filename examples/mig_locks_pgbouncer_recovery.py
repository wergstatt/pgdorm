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
)

SCHEMA = "ex_mig_locks_pgbouncer_recovery"

BASE_TABLES: tuple[pg.AnyTable, ...] = (
    Region,
    SpeciesType,
    LoyaltyTierType,
    BookingStatusType,
    BookingChannelType,
    Dormitory,
    Guest,
    Booking,
)


class AfterNotNull:
    class Guest(
        pg.Table, schema="desk", comment="Registered elephant guests across all dormitories."
    ):
        guest_id: pg.Col[int] = pg.pk()
        public_id: pg.Col[UUID] = pg.public_id()
        email: pg.Col[Email] = pg.col(
            unique=True, comment="Primary contact email for booking confirmations."
        )
        first_name: pg.Col[str]
        last_name: pg.Col[str]
        full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species_type_id: pg.Col[Species] = pg.col(default=Species.SAVANNA)
        phone: pg.Col[str]
        country: pg.Col[Country | None] = pg.col(default=None)
        birth_date: pg.Col[date | None] = pg.col(default=None)
        loyalty_tier_type_id: pg.Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
        peanut_points: pg.Col[int] = pg.col(default=0)
        reinforced_floor: pg.Col[bool] = pg.col(default=False)
        extra_peanuts: pg.Col[bool] = pg.col(default=False)
        mud_bath_access: pg.Col[bool] = pg.col(default=False)
        pillow: pg.Col[str | None] = pg.col(default=None)
        marketing_opt_in: pg.Col[bool] = pg.col(default=False)
        created_at: pg.Col[datetime] = pg.created_at()

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.last_name, cls.guest_id),
                pg.Index(
                    pg.func("lower", cls.last_name),
                    using=pg.enums.IndexMethod.GIN,
                    opclass="gin_trgm_ops",
                ),
            )


class AfterNote:
    class Booking(pg.Table, schema="desk"):
        booking_id: pg.Col[int] = pg.pk()
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        primary_guest_id: pg.Col[int] = pg.fk(
            AfterNotNull.Guest, on_delete=pg.enums.OnDelete.RESTRICT
        )
        booking_status_type_id: pg.Col[BookingStatus] = pg.col(default=BookingStatus.CONFIRMED)
        booking_channel_type_id: pg.Col[BookingChannel] = pg.col(default=BookingChannel.DIRECT)
        stay: pg.Col[pg.Range[date]]
        reference_code: pg.Col[str] = pg.col(unique=True)
        confirmation_note: pg.Col[str | None] = pg.col(default=None)
        created_at: pg.Col[datetime] = pg.created_at()
        updated_at: pg.Col[datetime] = pg.updated_at()


NOT_NULL_TABLES = replace_tables(BASE_TABLES, AfterNotNull.Guest)
WITH_NOTE_TABLES = replace_tables(NOT_NULL_TABLES, AfterNote.Booking)


async def recover_invalid_index_and_constraint(pool: pg.Pool) -> None:
    # Simulate an interrupted CREATE UNIQUE INDEX CONCURRENTLY (leaves indisvalid = false).
    try:
        await pgm.apply_ddl(
            pool,
            pgm.CreateIndex(
                table="booking",
                index=pgm.IndexSnapshot(
                    name="idx_booking_guest_bad",
                    columns=("primary_guest_id",),
                    unique=True,
                ),
            ),
            online=True,
            schema="desk",
        )
    except pg.UniqueViolationError:
        print("concurrent index failed on duplicate rows (left INVALID)")
        # => concurrent index failed on duplicate rows (left INVALID)

    # Simulate a crash right after step 0 of NOT NULL NOT VALID (leaves convalidated = false).
    nn_plan = pgm.compile_plan(
        [pgm.SetNotNull(table="guest", column="phone", constraint_name="guest_phone_not_null")],
        schema="desk",
        online=True,
    )
    await pgm.execute_step(pool, nn_plan.steps[0])

    # check_drift() detects BOTH broken catalog artifacts immediately!
    drift = await pgm.check_drift(pool, tables=BASE_TABLES)
    print(f"invalid_indexes={drift.invalid_indexes}")
    # => invalid_indexes=(('desk.booking', 'idx_booking_guest_bad'),)
    print(f"unvalidated_constraints={drift.unvalidated_constraints}")
    # => unvalidated_constraints=(('desk.guest', 'guest_phone_not_null'),)

    # Plan + sync: pgdorm drops the invalid index and validates NOT NULL automatically!
    plan = await pgm.plan_migration(pool, NOT_NULL_TABLES, title="recover")
    print(f"recovery ops: {[op.op_kind for op in plan.ops]}")
    # => recovery ops: ['drop_index', 'validate_constraint']

    await pgm.sync_schema(
        pool, NOT_NULL_TABLES, title="recover", policy=pgm.MigrationPolicy(allow_drift=True)
    )
    clean = await pgm.check_drift(pool, tables=NOT_NULL_TABLES)
    print(f"recovered in_sync={clean.in_sync} invalid={clean.invalid_indexes}")
    # => recovered in_sync=True invalid=()


async def pgbouncer_lease_lock_and_reclaim(pool: pg.Pool) -> None:
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)

    # Another runner behind PgBouncer holds an active RUNNING lease in _pgdorm.migration_record.
    lease_ver = pgm.new_migration_version()
    await pool.execute(
        pg.insert(pgm.MigrationRecord).values(
            pgm.MigrationRecord(
                target_schema=schema_name,
                version=lease_ver,
                title="other_runner",
                migration_mode_type_id=pgm.MigrationMode.SYNC,
                migration_status_type_id=pgm.MigrationStatus.RUNNING,
                checksum=UUID(int=1),
                locked_by="porto-pod-2:412",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    try:
        await pgm.sync_schema(pool, WITH_NOTE_TABLES, title="contend")
    except pgm.MigrationLockError:
        print("blocked by active PgBouncer-safe lease: MigrationLockError")
        # => blocked by active PgBouncer-safe lease: MigrationLockError

    # Once the crashed runner's lease expires, sync_schema reclaims it and completes cleanly!
    await pool.execute(
        pg.update(pgm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pgm.MigrationRecord.target_schema == schema_name)
            & (pgm.MigrationRecord.version == lease_ver)
        )
    )
    rec = await pgm.sync_schema(pool, WITH_NOTE_TABLES, title="add_confirmation_note")
    assert rec is not None
    print(f"lease reclaimed -> {rec.slug} status={rec.migration_status_type_id.name}")
    # => lease reclaimed -> <UTC_VER>_add_confirmation_note status=APPLIED


async def setup(pool: pg.Pool) -> None:
    await pgm.ensure_pgdorm_schema(pool)
    await pgm.sync_schema(pool, BASE_TABLES, title="init_bookings")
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


async def run(pool: pg.Pool) -> None:
    await recover_invalid_index_and_constraint(pool)
    await pgbouncer_lease_lock_and_reclaim(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

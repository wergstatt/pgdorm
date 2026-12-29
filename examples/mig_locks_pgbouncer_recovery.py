# Self-healing invalid index / unvalidated constraint recovery and PgBouncer-safe lease locks.

import asyncio
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pgdorm as pgd
import pgdorm.migrate as pgdm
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

BASE_TABLES: tuple[pgd.AnyTable, ...] = (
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
        pgd.Table, schema="desk", comment="Registered elephant guests across all dormitories."
    ):
        guest_id: pgd.Col[int] = pgd.pk()
        public_id: pgd.Col[UUID] = pgd.public_id()
        email: pgd.Col[Email] = pgd.col(
            unique=True, comment="Primary contact email for booking confirmations."
        )
        first_name: pgd.Col[str]
        last_name: pgd.Col[str]
        full_name: pgd.Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
        species_type_id: pgd.Col[Species] = pgd.col(default=Species.SAVANNA)
        phone: pgd.Col[str]
        country: pgd.Col[Country | None] = pgd.col(default=None)
        birth_date: pgd.Col[date | None] = pgd.col(default=None)
        loyalty_tier_type_id: pgd.Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
        peanut_points: pgd.Col[int] = pgd.col(default=0)
        reinforced_floor: pgd.Col[bool] = pgd.col(default=False)
        extra_peanuts: pgd.Col[bool] = pgd.col(default=False)
        mud_bath_access: pgd.Col[bool] = pgd.col(default=False)
        pillow: pgd.Col[str | None] = pgd.col(default=None)
        marketing_opt_in: pgd.Col[bool] = pgd.col(default=False)
        created_at: pgd.Col[datetime] = pgd.created_at()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(cls.last_name, cls.guest_id),
                pgd.Index(
                    pgd.Index.col(pgd.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                    using=pgd.enums.IndexMethod.GIN,
                ),
            )


class AfterNote:
    class Booking(pgd.Table, schema="desk"):
        booking_id: pgd.Col[int] = pgd.pk()
        dormitory_id: pgd.Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
        primary_guest_id: pgd.Col[int] = pgd.fk(
            AfterNotNull.Guest, on_delete=pgd.enums.OnDelete.RESTRICT
        )
        booking_status_type_id: pgd.Col[BookingStatus] = pgd.col(default=BookingStatus.CONFIRMED)
        booking_channel_type_id: pgd.Col[BookingChannel] = pgd.col(default=BookingChannel.DIRECT)
        stay: pgd.Col[pgd.types.Range[date]]
        reference_code: pgd.Col[str] = pgd.col(unique=True)
        confirmation_note: pgd.Col[str | None] = pgd.col(default=None)
        created_at: pgd.Col[datetime] = pgd.created_at()
        updated_at: pgd.Col[datetime] = pgd.updated_at()


NOT_NULL_TABLES = replace_tables(BASE_TABLES, AfterNotNull.Guest)
WITH_NOTE_TABLES = replace_tables(NOT_NULL_TABLES, AfterNote.Booking)


async def recover_invalid_index_and_constraint(pool: pgd.Pool) -> None:
    # Simulate an interrupted CREATE UNIQUE INDEX CONCURRENTLY (leaves indisvalid = false).
    try:
        await pgdm.apply_ddl(
            pool,
            pgdm.CreateIndex(
                table="booking",
                index=pgdm.IndexSnapshot(
                    name="idx_booking_guest_bad",
                    columns=("primary_guest_id",),
                    unique=True,
                ),
            ),
            online=True,
            schema="desk",
        )
    except pgd.errors.UniqueViolationError:
        print("concurrent index failed on duplicate rows (left INVALID)")
        # => concurrent index failed on duplicate rows (left INVALID)

    # Simulate a crash right after step 0 of NOT NULL NOT VALID (leaves convalidated = false).
    nn_plan = pgdm.compile_plan(
        [pgdm.SetNotNull(table="guest", column="phone", constraint_name="guest_phone_not_null")],
        schema="desk",
        online=True,
    )
    await pgdm.execute_step(pool, nn_plan.steps[0])

    # check_drift() detects BOTH broken catalog artifacts immediately!
    drift = await pgdm.check_drift(pool, tables=BASE_TABLES)
    print(f"invalid_indexes={drift.invalid_indexes}")
    # => invalid_indexes=(('desk.booking', 'idx_booking_guest_bad'),)
    print(f"unvalidated_constraints={drift.unvalidated_constraints}")
    # => unvalidated_constraints=(('desk.guest', 'guest_phone_not_null'),)

    # Plan + sync: pgdorm drops the invalid index and validates NOT NULL automatically!
    plan = await pgdm.plan_migration(pool, NOT_NULL_TABLES, title="recover")
    print(f"recovery ops: {[op.op_kind for op in plan.ops]}")
    # => recovery ops: ['drop_index', 'validate_constraint']

    await pgdm.sync_schema(
        pool, NOT_NULL_TABLES, title="recover", policy=pgdm.MigrationPolicy(allow_drift=True)
    )
    clean = await pgdm.check_drift(pool, tables=NOT_NULL_TABLES)
    print(f"recovered in_sync={clean.in_sync} invalid={clean.invalid_indexes}")
    # => recovered in_sync=True invalid=()


async def pgbouncer_lease_lock_and_reclaim(pool: pgd.Pool) -> None:
    (schema_name,) = await pool.one(pgd.select_expr(pgd.fn.current_schema()))
    assert isinstance(schema_name, str)

    # Another runner behind PgBouncer holds an active RUNNING lease in _pgdm.migration_record.
    lease_ver = pgdm.new_migration_version()
    await pool.execute(
        pgd.insert(pgdm.MigrationRecord).values(
            pgdm.MigrationRecord(
                target_schema=schema_name,
                version=lease_ver,
                title="other_runner",
                migration_mode_type_id=pgdm.MigrationMode.SYNC,
                migration_status_type_id=pgdm.MigrationStatus.RUNNING,
                checksum=UUID(int=1),
                locked_by="porto-pod-2:412",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    try:
        await pgdm.sync_schema(pool, WITH_NOTE_TABLES, title="contend")
    except pgdm.MigrationLockError:
        print("blocked by active PgBouncer-safe lease: MigrationLockError")
        # => blocked by active PgBouncer-safe lease: MigrationLockError

    # Once the crashed runner's lease expires, sync_schema reclaims it and completes cleanly!
    await pool.execute(
        pgd.update(pgdm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pgdm.MigrationRecord.target_schema == schema_name)
            & (pgdm.MigrationRecord.version == lease_ver)
        )
    )
    rec = await pgdm.sync_schema(pool, WITH_NOTE_TABLES, title="add_confirmation_note")
    assert rec is not None
    print(f"lease reclaimed -> {rec.slug} status={rec.migration_status_type_id.name}")
    # => lease reclaimed -> <UTC_VER>_add_confirmation_note status=APPLIED


async def setup(pool: pgd.Pool) -> None:
    await pgdm.ensure_pgdorm_schema(pool)
    await pgdm.sync_schema(pool, BASE_TABLES, title="init_bookings")
    (dorm_id,) = await pool.one(
        pgd.insert(Dormitory)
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
        pgd.insert(Guest)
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
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm_id,
                    primary_guest_id=guest_id,
                    stay=pgd.types.Range(lower=date(2026, 6, 1), upper=date(2026, 6, 4)),
                    reference_code="BK-1001",
                ),
                Booking(
                    dormitory_id=dorm_id,
                    primary_guest_id=guest_id,
                    stay=pgd.types.Range(lower=date(2026, 6, 5), upper=date(2026, 6, 8)),
                    reference_code="BK-1002",
                ),
            ],
        )
    )


async def run(pool: pgd.Pool) -> None:
    await recover_invalid_index_and_constraint(pool)
    await pgbouncer_lease_lock_and_reclaim(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

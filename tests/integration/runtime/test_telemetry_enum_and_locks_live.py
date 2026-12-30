"""Live PostgreSQL integration tests for pipeline timing, unknown enums, and DDL lock timeouts."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import psycopg
import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
from tests.test_support.codecs_ddl_fixtures import (
    AccountWithStatus,
    CustomAccount,
    CustomInvoice,
    InvoiceStatus,
)
from tests.test_support.dorm import (
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Guest,
    LoyaltyTierType,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
)

pytestmark = pytest.mark.integration


@dataclass(frozen=True, kw_only=True, slots=True)
class _GuestSpeciesDto:
    guest_id: int
    species_type_id: SpeciesType


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormGuestsDto:
    guest_id: int
    email: str
    species_type_id: SpeciesType


async def test_per_statement_timing_names_row_locked_statement_and_correlates_retries(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region)
    r1, r2 = await pg_db.all(
        pgd.insert(Region)
        .values([Region(code="A1", name="Alpha"), Region(code="B2", name="Beta")])
        .returning(Region)
    )

    pool_a = await pgd.Pool.connect(pg_db.dsn, max_size=2)
    pool_b = await pgd.Pool.connect(pg_db.dsn, max_size=2)
    try:
        # Warm up pool_b connection so fast_1 is not skewed by first-connect jitter under PgBouncer.
        assert await pool_b.scalar(pgd.lit(1)) == 1

        # Hold a row lock on r2 from pool_a for 300ms while pool_b runs a 3-stmt pipeline.
        lock_acquired = asyncio.Event()

        async def _hold_lock() -> None:
            async with pool_a.transaction() as tx:
                await tx.one(
                    pgd.select(Region).where(Region.region_id == r2.region_id).for_update()
                )
                lock_acquired.set()
                await asyncio.sleep(0.30)

        holder = asyncio.create_task(_hold_lock())
        await lock_acquired.wait()

        async with (
            pool_b.trace(per_statement_timing=True) as tr,
            pool_b.transaction() as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            pipe.add(pgd.select(Region).where(Region.region_id == r1.region_id).tag("fast_1"))
            pipe.add(
                pgd.update(Region)
                .set(name="Beta-updated")
                .where(Region.region_id == r2.region_id)
                .tag("slow_locked")
            )
            pipe.add(pgd.select(Region).where(Region.region_id == r1.region_id).tag("fast_2"))
        await holder

        by_tag = {s.op_tag: s for s in tr.statements if s.op_tag is not None}
        assert by_tag["slow_locked"].wall_us is not None
        assert by_tag["fast_1"].wall_us is not None
        assert by_tag["fast_2"].wall_us is not None
        # The row-locked statement must dominate arrival delta (> 100ms vs fast reads).
        assert by_tag["slow_locked"].wall_us >= 100_000
        assert by_tag["slow_locked"].wall_us > by_tag["fast_1"].wall_us * 3
        assert by_tag["slow_locked"].wall_us > by_tag["fast_2"].wall_us * 3

        # Transaction correlation across retry_transaction attempts
        attempts_seen = 0
        async with pool_b.trace() as tr_retry:

            async def _serializable_work(tx: pgd.Transaction) -> str:
                nonlocal attempts_seen
                attempts_seen += 1
                await tx.one(pgd.select(Region).where(Region.region_id == r1.region_id))
                if attempts_seen == 1:
                    raise pgd.errors.SerializationFailureError("simulated serialization failure")
                await tx.execute(
                    pgd.update(Region)
                    .set(name="Alpha-retried")
                    .where(Region.region_id == r1.region_id)
                )
                return "done"

            res = await pool_b.retry_transaction(
                _serializable_work,
                retry=pgd.RetryPolicy(max_attempts=3, base_delay=0.005, max_delay=0.01),
            )
            assert res == "done"

        tx_flushes = [f for f in tr_retry.flushes if f.tx_id is not None]
        assert len({f.tx_id for f in tx_flushes}) == 1
        assert {f.attempt for f in tx_flushes} == {1, 2}
    finally:
        await pool_a.close()
        await pool_b.close()


async def test_unknown_type_table_and_pg_enum_members_raise_unknown_enum_member_error(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest)
    snap = await pgdm.introspect_schema(pg_db, "core")
    sp_tbl = pgdm.SnapshotTables(snap)["species_type"]
    desk_snap = await pgdm.introspect_schema(pg_db, "desk")
    g_tbl = pgdm.SnapshotTables(desk_snap)["guest"]
    # Insert code 999 into core.species_type and update a Guest to reference 999
    seeded_guest = await pg_db.one(
        pgd.insert(Guest)
        .values(
            Guest(
                email="woolly@dorm.test",
                first_name="Manny",
                last_name="Ice",
                species_type_id=SpeciesType.SAVANNA,
                peanut_points=10,
            )
        )
        .returning(Guest)
    )
    async with pg_db.transaction() as tx:
        await tx.execute(
            pgd.insert(sp_tbl).values({"species_type_id": 999, "code": "woolly"}, by_name=True)
        )
        await tx.execute(
            pgd.update(g_tbl)
            .set(species_type_id=999)
            .where(pgdm.SnapshotTables(desk_snap).col("guest", "guest_id") == seeded_guest.guest_id)
        )

    # 1. Whole row
    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_row:
        await pg_db.all(pgd.select(Guest))
    assert exc_row.value.value == 999
    assert exc_row.value.enum_type is SpeciesType
    assert "species_type_id" in str(exc_row.value)

    # 2. Single column
    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_col:
        await pg_db.scalars(pgd.select(Guest).columns(Guest.species_type_id))
    assert exc_col.value.value == 999

    # DTO hydration path
    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_dto:
        await pg_db.all(
            pgd.select(Guest).columns(Guest.guest_id, Guest.species_type_id).into(_GuestSpeciesDto)
        )
    assert exc_dto.value.value == 999

    # 4. PostgreSQL ENUM (CustomInvoice.status) after adding a new label in PG
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS codecs_inc")
        await conn.execute("CREATE EXTENSION IF NOT EXISTS citext")
        await conn.execute("CREATE TYPE codecs_inc.invoice_status AS ENUM ('open', 'paid')")
        await conn.execute(
            "CREATE DOMAIN codecs_inc.email_domain AS text CHECK (length(VALUE) > 0)"
        )
    await pg_db.create_all(CustomAccount, CustomInvoice)
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute("ALTER TYPE codecs_inc.invoice_status ADD VALUE 'house_cut'")
    acct = await pg_db.one(
        pgd.insert(CustomAccount).values(CustomAccount(name="Acme")).returning(CustomAccount)
    )
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute(
            "INSERT INTO codecs_inc.custom_invoice "
            "(custom_account_id, status, statuses, ci, cis, email_dom, email_doms) "
            "VALUES (%s, 'house_cut', ARRAY['house_cut']::codecs_inc.invoice_status[], "
            "'a', ARRAY['a']::citext[], 'a@b.c', ARRAY['a@b.c']::codecs_inc.email_domain[])",
            (acct.custom_account_id,),
        )

    # Whole row, single column, and nested include() all raise UnknownEnumMemberError
    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_enum:
        await pg_db.all(pgd.select(CustomInvoice))
    assert exc_enum.value.value == "house_cut"
    assert exc_enum.value.enum_type is InvoiceStatus

    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_enum_col:
        await pg_db.scalars(pgd.select(CustomInvoice).columns(CustomInvoice.status))
    assert exc_enum_col.value.value == "house_cut"

    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_enum_inc:
        await pg_db.all(
            pgd.select(CustomAccount)
            .include(pgd.include(CustomInvoice, alias="invoices"))
            .into(AccountWithStatus)
        )
    assert exc_enum_inc.value.value == "house_cut"


async def test_apply_ddl_and_drop_partition_respect_lock_timeout_under_open_reader(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(
        SpeciesType, RoomCategoryType, Region, Dormitory, Room, DoorEvent, FrontDeskNote
    )
    reg = await pg_db.one(
        pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region)
    )
    dorm = await pg_db.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="LIS",
                name="Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2020, 1, 1),
                city_tax=Decimal("1.00"),
            )
        )
        .returning(Dormitory)
    )
    await pg_db.create_partitions(
        DoorEvent,
        [
            (
                "door_event_2026_01",
                pgd.PartitionBounds.range(
                    datetime(2026, 1, 1, tzinfo=UTC),
                    datetime(2026, 2, 1, tzinfo=UTC),
                ),
            ),
        ],
    )

    reader_pool = await pgd.Pool.connect(pg_db.dsn, max_size=2)
    ddl_pool = await pgd.Pool.connect(pg_db.dsn, max_size=2)
    try:
        reader_ready = asyncio.Event()
        release_reader = asyncio.Event()

        async def _open_reader() -> None:
            async with reader_pool.read_transaction() as rtx:
                await rtx.all(
                    pgd.select(Dormitory).where(Dormitory.dormitory_id == dorm.dormitory_id)
                )
                await rtx.all(pgd.select(DoorEvent))
                reader_ready.set()
                await release_reader.wait()

        reader_task = asyncio.create_task(_open_reader())
        await reader_ready.wait()

        # 1. apply_ddl with short LockPolicy fails fast instead of blocking forever
        t0 = asyncio.get_running_loop().time()
        with pytest.raises(pgdm.MigrationLockError, match="dormitory"):
            await pgdm.apply_ddl(
                ddl_pool,
                pgdm.AddColumn(
                    table=Dormitory,
                    column=pgdm.ColumnSnapshot(name="blocked_col", pg_type="text", nullable=True),
                ),
                schema="core",
                lock_policy=pgdm.LockPolicy(lock_timeout="100ms", lock_retries=1),
            )
        assert (asyncio.get_running_loop().time() - t0) < 2.0

        # 2. drop_partition with short lock_timeout also fails fast instead of queuing readers
        t1 = asyncio.get_running_loop().time()
        with pytest.raises(pgd.errors.LockNotAvailableError):
            await ddl_pool.drop_partition(
                DoorEvent,
                "door_event_2026_01",
                concurrently=False,
                lock_timeout="100ms",
            )
        assert (asyncio.get_running_loop().time() - t1) < 2.0

        release_reader.set()
        await reader_task
    finally:
        await reader_pool.close()
        await ddl_pool.close()

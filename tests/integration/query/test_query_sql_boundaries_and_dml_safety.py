"""Live PostgreSQL integration tests for query SQL boundaries and DML safety invariants."""

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Booking,
    BookingStatus,
    CardPayment,
    Charge,
    Guest,
    LoyaltyTier,
    Payment,
    Room,
    Species,
)
from tests.test_support.factories import seed_full_dorm


async def test_op_tag_prevents_comment_breakout_on_select_and_delete(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    guest_rel = f"{Guest.__pg_schema__}.{Guest.__pg_table__}"

    leaked_direct = await dorm_db.all(
        pgd.select(Room)
        .columns(Room.number)
        .where(Room.room_id == -999)
        .tag(f"**// UNION ALL SELECT email FROM {guest_rel} --")
    )

    tx_pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    try:
        leaked_tx = await tx_pool.all(
            pgd.select(Room).where(Room.room_id == -999).tag("**// OR TRUE --")
        )
        await tx_pool.execute(
            pgd.delete(Payment).where(Payment.payment_id == -999_999).tag("**// OR TRUE --")
        )
        remaining = await tx_pool.all(pgd.select(Payment))
    finally:
        await tx_pool.close()

    assert leaked_direct == []
    assert leaked_tx == []
    assert len(remaining) == len(seed.payments)


async def test_custom_type_cast_rejects_raw_sql_fragments_on_select_and_delete(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    guest_rel = f"{Guest.__pg_schema__}.{Guest.__pg_table__}"

    leaked_rows: list[tuple[object, ...]] = []
    direct_rejected = False
    try:
        leaked_rows = await dorm_db.all(
            pgd.select_expr(
                pgd.cast(
                    pgd.lit(1),
                    f"custom:INT), (SELECT string_agg(email, ',') FROM {guest_rel}) AS leaked, (1",
                    returns=int,
                )
            )
        )
    except TypeError, ValueError, pgd.errors.QueryBuildError:
        direct_rejected = True

    in_any_rejected = False
    try:
        pgd.compile(
            pgd.select(Room).where(pgd.lit("a", pg_type="custom:TEXT) OR TRUE --").in_any(["a"]))
        )
    except TypeError, ValueError, pgd.errors.QueryBuildError:
        in_any_rejected = True

    tx_pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    tx_rejected = False
    try:
        try:
            await tx_pool.execute(
                pgd.delete(Payment).where(
                    pgd.cast(
                        Payment.payment_id,
                        "custom:BIGINT) > 0 OR (payment_id",
                        returns=int,
                    )
                    == -999_999
                )
            )
        except TypeError, ValueError, pgd.errors.QueryBuildError:
            tx_rejected = True
        remaining = await tx_pool.all(pgd.select(Payment))
    finally:
        await tx_pool.close()

    assert direct_rejected, f"expected rejection, got leaked rows: {leaked_rows!r}"
    assert in_any_rejected
    assert tx_rejected
    assert len(remaining) == len(seed.payments)


async def test_writable_cte_returning_tsvector_executes_dml_once(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    target = seed.guests[0]
    orig_points = target.peanut_points

    cold_pool = await pgd.Pool.connect(dorm_db.dsn, max_size=1)
    try:
        name_vec = pgd.fn.to_tsvector(Guest.first_name).alias("name_vec")
        bump = pgd.cte(
            "bump",
            pgd.update(Guest)
            .set(peanut_points=Guest.peanut_points + 10)
            .where(Guest.guest_id == target.guest_id)
            .returning(
                Guest.guest_id,
                Guest.peanut_points,
                name_vec,
            ),
        )
        stmt = pgd.with_(
            bump,
            query=pgd.select(bump).columns(
                bump[Guest.guest_id],
                bump[Guest.peanut_points],
                bump[name_vec],
            ),
        )
        rows = await cold_pool.all(stmt)
        persisted = await cold_pool.one(pgd.select(Guest).where(Guest.guest_id == target.guest_id))
    finally:
        await cold_pool.close()

    assert len(rows) == 1
    assert rows[0][1] == orig_points + 10
    assert persisted.peanut_points == orig_points + 10


async def test_merge_using_rows_with_array_column_preserves_row_cardinality_and_type(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    r0, r1 = seed.rooms[0], seed.rooms[1]
    batch = [
        Room(
            dormitory_id=r0.dormitory_id,
            number=r0.number,
            floor=7,
            room_category_type_id=r0.room_category_type_id,
            max_weight_kg=r0.max_weight_kg,
            max_guests=r0.max_guests,
            amenities=["peanut_bar", "spa"],
        ),
        Room(
            dormitory_id=r1.dormitory_id,
            number=r1.number,
            floor=8,
            room_category_type_id=r1.room_category_type_id,
            max_weight_kg=r1.max_weight_kg,
            max_guests=r1.max_guests,
            amenities=["mud_pool", "balcony"],
        ),
    ]

    before_count = len(await dorm_db.all(pgd.select(Room)))
    actions = await dorm_db.all(
        pgd.merge(Room)
        .using_rows(batch)
        .on(Room.dormitory_id, Room.number)
        .when_matched_update(Room.floor.to(Room.floor))
        .when_not_matched_insert(
            dormitory_id=pgd.lit(r0.dormitory_id),
            number=pgd.func(
                "coalesce",
                Room.alias("s").number,
                pgd.func(
                    "concat",
                    pgd.lit("P"),
                    pgd.func(
                        "substr",
                        pgd.func("md5", pgd.func("random").cast(str)),
                        pgd.lit(1, pg_type="int4"),
                        pgd.lit(5, pg_type="int4"),
                    ),
                ),
            ),
            floor=pgd.lit(99),
            room_category_type_id=pgd.lit(r0.room_category_type_id),
            max_weight_kg=pgd.lit(1000),
            max_guests=pgd.lit(1),
            amenities=pgd.lit(["extra"], pg_type="text[]"),
        )
        .returning(pgd.fn.merge_action(), Room.number, Room.floor)
    )
    after_count = len(await dorm_db.all(pgd.select(Room)))

    assert after_count == before_count
    assert [a[0] for a in actions] == ["UPDATE", "UPDATE"]


async def test_dml_source_relations_enforce_sti_variant_discriminator(dorm_db: TestDB) -> None:
    await seed_full_dorm(dorm_db)
    card_payments = await dorm_db.all(pgd.select(CardPayment))
    card_booking_ids = {p.booking_id for p in card_payments}
    all_bookings = await dorm_db.all(pgd.select(Booking))
    assert len(all_bookings) > len(card_booking_ids)

    await dorm_db.execute(
        pgd.update(Booking)
        .set(booking_status_type_id=BookingStatus.CANCELLED)
        .from_(CardPayment)
        .where(CardPayment.booking_id == Booking.booking_id)
    )
    cancelled_ids = {
        b.booking_id
        for b in await dorm_db.all(
            pgd.select(Booking).where(Booking.booking_status_type_id == BookingStatus.CANCELLED)
        )
    }

    all_charges_before = await dorm_db.all(pgd.select(Charge))
    deleted_charge_ids = {
        r[0]
        for r in await dorm_db.all(
            pgd.delete(Charge)
            .using(CardPayment)
            .where(CardPayment.booking_id == Charge.booking_id)
            .returning(Charge.charge_id)
        )
    }
    deleted_booking_ids = {
        c.booking_id for c in all_charges_before if c.charge_id in deleted_charge_ids
    }

    merged_booking_ids = {
        r[0]
        for r in await dorm_db.all(
            pgd.merge(Booking)
            .using(CardPayment)
            .on((Booking.booking_id, CardPayment.booking_id))
            .when_matched_update(
                Booking.booking_status_type_id.to(pgd.lit(BookingStatus.CONFIRMED))
            )
            .returning(Booking.booking_id)
        )
    }

    assert cancelled_ids == card_booking_ids
    assert deleted_booking_ids == card_booking_ids
    assert merged_booking_ids == card_booking_ids


async def test_prepared_queries_apply_type_decorator_on_select_insert_and_update(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    target = seed.guests[0]

    pq_select = pgd.prepare(lambda email: pgd.select(Guest).where(Guest.email == email))
    direct_rows = await dorm_db.all(pgd.select(Guest).where(Guest.email == target.email.upper()))
    prepared_rows = await dorm_db.all(pq_select.bind(email=target.email.upper()))

    pq_insert = pgd.prepare(
        lambda email: (
            pgd.insert(Guest)
            .values(
                Guest(
                    email="placeholder@savanna.org",
                    first_name="Prepared",
                    last_name="Elephant",
                    species_type_id=Species.SAVANNA,
                    country="PT",
                    loyalty_tier_type_id=LoyaltyTier.GOLD,
                ),
                email=email,
            )
            .returning(Guest.email)
        )
    )
    (inserted_email,) = await dorm_db.one(pq_insert.bind(email="NEW.UPPER@SAVANNA.ORG"))

    pq_update = pgd.prepare(
        lambda gid, email: (
            pgd.update(Guest).set(email=email).where(Guest.guest_id == gid).returning(Guest.email)
        )
    )
    (updated_email,) = await dorm_db.one(
        pq_update.bind(gid=target.guest_id, email="UPDATED.UPPER@SAVANNA.ORG")
    )

    assert len(direct_rows) == 1
    assert len(prepared_rows) == 1
    assert inserted_email == "new.upper@savanna.org"
    assert updated_email == "updated.upper@savanna.org"


async def test_bulk_insert_default_only_rows_live(pg_db: TestDB) -> None:
    """Bulk inserting multiple default-only rows emits valid VALUES (DEFAULT), (DEFAULT) SQL."""
    from tests.test_support.model_fixtures import ExplicitNoneFilterTable

    await pg_db.create_all(ExplicitNoneFilterTable)
    inserted = await pg_db.all(
        pgd.insert([ExplicitNoneFilterTable(), ExplicitNoneFilterTable()]).returning(
            ExplicitNoneFilterTable
        )
    )
    assert len(inserted) == 2
    assert inserted[0].explicit_none_filter_table_id != inserted[1].explicit_none_filter_table_id

    more = await pg_db.all(
        pgd.insert(ExplicitNoneFilterTable)
        .values(
            [pgd.Create(ExplicitNoneFilterTable), pgd.Create(ExplicitNoneFilterTable)],
        )
        .returning(ExplicitNoneFilterTable)
    )
    assert len(more) == 2
    assert len(await pg_db.all(pgd.select(ExplicitNoneFilterTable))) == 4

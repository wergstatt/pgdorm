"""Live PostgreSQL integration tests for query SQL boundaries and DML safety invariants."""

import pytest

import pgdorm as pg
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Single-pass tag sanitization turns '**//' into '*/', breaking out of /* op:... */ "
        "on live PostgreSQL to exfiltrate desk.guest emails and delete all desk.payment rows"
    ),
)
async def test_op_tag_prevents_comment_breakout_on_select_and_delete(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    guest_rel = f"{Guest.__pg_schema__}.{Guest.__pg_table__}"

    leaked_direct = await dorm_db.all(
        pg.select(Room)
        .columns(Room.number)
        .where(Room.room_id == -999)
        .tag(f"**// UNION ALL SELECT email FROM {guest_rel} --")
    )

    tx_pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    try:
        leaked_tx = await tx_pool.all(
            pg.select(Room).where(Room.room_id == -999).tag("**// OR TRUE --")
        )
        await tx_pool.execute(
            pg.delete(Payment).where(Payment.payment_id == -999_999).tag("**// OR TRUE --")
        )
        remaining = await tx_pool.all(pg.select(Payment))
    finally:
        await tx_pool.close()

    assert leaked_direct == []
    assert leaked_tx == []
    assert len(remaining) == len(seed.payments)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Unvalidated custom: type specs in pg.cast() and .in_any() emit raw SQL fragments into "
        "CAST(... AS ...), exfiltrating desk.guest emails and wiping desk.payment despite WHERE"
    ),
)
async def test_custom_type_cast_rejects_raw_sql_fragments_on_select_and_delete(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    guest_rel = f"{Guest.__pg_schema__}.{Guest.__pg_table__}"

    leaked_rows: list[tuple[object, ...]] = []
    direct_rejected = False
    try:
        leaked_rows = await dorm_db.all(
            pg.select_expr(
                pg.cast(
                    pg.lit(1),
                    f"custom:INT), (SELECT string_agg(email, ',') FROM {guest_rel}) AS leaked, (1",
                )
            )
        )
    except TypeError, ValueError, pg.QueryBuildError:
        direct_rejected = True

    in_any_rejected = False
    try:
        pg.compile(
            pg.select(Room).where(pg.lit("a", pg_type="custom:TEXT) OR TRUE --").in_any(["a"]))
        )
    except TypeError, ValueError, pg.QueryBuildError:
        in_any_rejected = True

    tx_pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    tx_rejected = False
    try:
        try:
            await tx_pool.execute(
                pg.delete(Payment).where(
                    pg.cast(Payment.payment_id, "custom:BIGINT) > 0 OR (payment_id") == -999_999
                )
            )
        except TypeError, ValueError, pg.QueryBuildError:
            tx_rejected = True
        remaining = await tx_pool.all(pg.select(Payment))
    finally:
        await tx_pool.close()

    assert direct_rejected, f"expected rejection, got leaked rows: {leaked_rows!r}"
    assert in_any_rejected
    assert tx_rejected
    assert len(remaining) == len(seed.payments)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Writable CTE returning an unknown-OID column (tsvector) on a cold connection executes "
        "the data-modifying UPDATE twice, persisting +20 peanut_points instead of +10"
    ),
)
async def test_writable_cte_returning_tsvector_executes_dml_once(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    target = seed.guests[0]
    orig_points = target.peanut_points

    cold_pool = await pg.Pool.connect(dorm_db.dsn, max_size=1)
    try:
        bump = pg.cte(
            "bump",
            pg.update(Guest)
            .set(peanut_points=Guest.peanut_points + 10)
            .where(Guest.guest_id == target.guest_id)
            .returning(
                Guest.guest_id,
                Guest.peanut_points,
                pg.to_tsvector(Guest.first_name).alias("name_vec"),
            ),
        )
        stmt = pg.with_(
            bump,
            query=pg.select(bump).columns(
                bump.col("guest_id"),
                bump.col("peanut_points"),
                bump.col("name_vec"),
            ),
        )
        rows = await cold_pool.all(stmt)
        persisted = await cold_pool.one(pg.select(Guest).where(Guest.guest_id == target.guest_id))
    finally:
        await cold_pool.close()

    assert len(rows) == 1
    assert rows[0][1] == orig_points + 10
    assert persisted.peanut_points == orig_points + 10


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Merge.using_rows() passes 2D array columns to unnest(), flattening 2 existing Room rows "
        "into 4 source rows and inserting 2 phantom rows while breaking array column assignment"
    ),
)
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

    before_count = len(await dorm_db.all(pg.select(Room)))
    actions = await dorm_db.all(
        pg.merge(Room)
        .using_rows(batch)
        .on(Room.dormitory_id, Room.number)
        .when_matched_update(Room.floor.to(Room.floor))
        .when_not_matched_insert(
            dormitory_id=pg.lit(r0.dormitory_id),
            number=pg.func(
                "coalesce",
                pg.col_ref("number", table="s"),
                pg.func(
                    "concat",
                    pg.lit("P"),
                    pg.func(
                        "substr",
                        pg.func("md5", pg.func("random").cast("text")),
                        pg.lit(1, pg_type="int4"),
                        pg.lit(5, pg_type="int4"),
                    ),
                ),
            ),
            floor=pg.lit(99),
            room_category_type_id=pg.lit(r0.room_category_type_id),
            max_weight_kg=pg.lit(1000),
            max_guests=pg.lit(1),
            amenities=pg.lit(["extra"], pg_type="text[]"),
        )
        .returning(pg.merge_action(), Room.number, Room.floor)
    )
    after_count = len(await dorm_db.all(pg.select(Room)))

    assert after_count == before_count
    assert [a[0] for a in actions] == ["UPDATE", "UPDATE"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "UPDATE ... FROM, DELETE ... USING, and MERGE ... USING omit STI variant discriminators "
        "on source tables, mutating and deleting rows matched by non-CardPayment variants"
    ),
)
async def test_dml_source_relations_enforce_sti_variant_discriminator(dorm_db: TestDB) -> None:
    await seed_full_dorm(dorm_db)
    card_payments = await dorm_db.all(pg.select(CardPayment))
    card_booking_ids = {p.booking_id for p in card_payments}
    all_bookings = await dorm_db.all(pg.select(Booking))
    assert len(all_bookings) > len(card_booking_ids)

    await dorm_db.execute(
        pg.update(Booking)
        .set(booking_status_type_id=BookingStatus.CANCELLED)
        .from_(CardPayment)
        .where(CardPayment.booking_id == Booking.booking_id)
    )
    cancelled_ids = {
        b.booking_id
        for b in await dorm_db.all(
            pg.select(Booking).where(Booking.booking_status_type_id == BookingStatus.CANCELLED)
        )
    }

    all_charges_before = await dorm_db.all(pg.select(Charge))
    deleted_charge_ids = {
        r[0]
        for r in await dorm_db.all(
            pg.delete(Charge)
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
            pg.merge(Booking)
            .using(CardPayment)
            .on((Booking.booking_id, CardPayment.booking_id))
            .when_matched_update(Booking.booking_status_type_id.to(pg.lit(BookingStatus.CONFIRMED)))
            .returning(Booking.booking_id)
        )
    }

    assert cancelled_ids == card_booking_ids
    assert deleted_booking_ids == card_booking_ids
    assert merged_booking_ids == card_booking_ids


@pytest.mark.xfail(
    strict=True,
    reason=(
        "pg.prepare() bind_slots skips TypeDecorator.process_bind_param (LowerEmail), returning "
        "0 rows on prepared SELECT and persisting raw uppercase emails on prepared INSERT/UPDATE"
    ),
)
async def test_prepared_queries_apply_type_decorator_on_select_insert_and_update(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    target = seed.guests[0]

    pq_select = pg.prepare(lambda email: pg.select(Guest).where(Guest.email == email))
    direct_rows = await dorm_db.all(pg.select(Guest).where(Guest.email == target.email.upper()))
    prepared_rows = await dorm_db.all(pq_select.bind(email=target.email.upper()))

    pq_insert = pg.prepare(
        lambda email: (
            pg.insert(Guest)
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

    pq_update = pg.prepare(
        lambda gid, email: (
            pg.update(Guest).set(email=email).where(Guest.guest_id == gid).returning(Guest.email)
        )
    )
    (updated_email,) = await dorm_db.one(
        pq_update.bind(gid=target.guest_id, email="UPDATED.UPPER@SAVANNA.ORG")
    )

    assert len(direct_rows) == 1
    assert len(prepared_rows) == 1
    assert inserted_email == "new.upper@savanna.org"
    assert updated_email == "updated.upper@savanna.org"

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Range
from pgdorm.testing import (
    TestDB,
)
from tests.integration.features.pg18.schema import ShopOrder
from tests.test_support.dorm import Rate, RoomAssignment, RoomCategory
from tests.test_support.factories import seed_full_dorm


async def test_uuidv7_virtual_generated_and_returning_old_new(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    await pg_db.create_all(ShopOrder)

    # Client-generated UUIDv7 is already populated before touching Postgres!
    draft = ShopOrder(subtotal=Decimal("100.00"))
    assert draft.correlation_id.version == 7

    created = await pg_db.one(
        pg.insert(ShopOrder).values(draft).returning(ShopOrder).tag("pg18.insert_order")
    )
    assert created.shop_order_id.version == 7
    assert created.correlation_id == draft.correlation_id
    assert created == pg_snapshot(name="created_order")

    # Attempting to write to a VIRTUAL generated column fails fast in Python
    with pytest.raises(ValueError, match="generated column"):
        pg.update(ShopOrder).set(total=Decimal("999.00"))

    # PG 18 RETURNING OLD & NEW computes before/after deltas in 1 statement with zero triggers!
    delta = await pg_db.one(
        pg.update(ShopOrder)
        .set(subtotal=Decimal("250.00"))
        .where(ShopOrder.shop_order_id == created.shop_order_id)
        .returning(
            ShopOrder.shop_order_id,
            pg.old(ShopOrder.subtotal),
            pg.new(ShopOrder.subtotal),
            pg.old(ShopOrder.total),
            pg.new(ShopOrder.total),
        )
        .tag("pg18.update_order_returning_old_new")
    )
    assert delta == pg_snapshot(name="order_update_old_new")

    q_upd_old_new = (
        pg.update(ShopOrder)
        .set(subtotal=Decimal("250.00"))
        .where(ShopOrder.shop_order_id == pg.new_uuidv7())
        .returning(pg.old(ShopOrder.total), pg.new(ShopOrder.total))
        .tag("pg18.update_order_returning_old_new")
    )
    assert await pg_db.explain(q_upd_old_new, disable_seqscan=True) is not None


async def test_temporal_without_overlaps_and_range_codec(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    room = seed.rooms[2]  # seeded stay: 2026-05-01 .. 2026-05-04 for the first Lisbon booking
    second_booking = seed.bookings[1]
    adjacent = Range(lower=date(2026, 5, 4), upper=date(2026, 5, 7))
    overlapping = Range(lower=date(2026, 5, 3), upper=date(2026, 5, 5))

    # Adjacent (non-overlapping) half-open range succeeds!
    await dorm_db.execute(
        pg.insert(RoomAssignment).values(
            RoomAssignment(
                room_id=room.room_id, stay=adjacent, booking_id=second_booking.booking_id
            )
        )
    )

    # Overlapping range for the same room is rejected natively by PG 18 WITHOUT OVERLAPS PK!
    with pytest.raises(pg.ExclusionViolationError) as exc_info:
        await dorm_db.execute(
            pg.insert(RoomAssignment).values(
                RoomAssignment(
                    room_id=room.room_id, stay=overlapping, booking_id=second_booking.booking_id
                )
            )
        )
    tpk_name = RoomAssignment.__pg_resolved_temporal__[0].name
    assert tpk_name is not None
    assert exc_info.value.sqlstate == "23P01"
    assert exc_info.value.constraint == tpk_name

    # Range overlap query (`&&`) hits the PG 18 temporal GiST PK index!
    q_overlap = (
        pg.select(RoomAssignment)
        .where((RoomAssignment.room_id == room.room_id) & RoomAssignment.stay.overlaps(overlapping))
        .order_by(RoomAssignment.stay.asc())
        .tag("pg18.find_overlapping_assignments")
    )
    hits = await dorm_db.all(q_overlap)
    assert [h.stay for h in hits] == [
        Range(lower=date(2026, 5, 1), upper=date(2026, 5, 4)),
        adjacent,
    ]

    plan_overlap = await dorm_db.explain(q_overlap, disable_seqscan=True)
    plan_overlap.assert_no_seq_scan()
    plan_overlap.assert_uses_index(tpk_name)


async def test_create_all_gist_extension_hint_and_error_passthrough(pg_db: TestDB) -> None:
    # A column type without a GiST opclass (text[] has none in btree_gist) triggers PG 42704
    # on `access method "gist"`, exercising the actionable btree_gist hint in create_all().
    class ArrayTemporalSlot(pg.Table, schema="public"):
        tags: pg.Col[list[str]] = pg.col()
        during: pg.Col[Range[datetime]] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.TemporalPrimaryKey(cls.tags, cls.during),)

    with pytest.raises(pg.SchemaLintError, match="btree_gist") as exc_info:
        await pg_db.create_all(ArrayTemporalSlot)
    assert isinstance(exc_info.value.__cause__, pg.PostgresError)
    assert exc_info.value.__cause__.sqlstate == "42704"

    # Unrelated DDL PostgresErrors still propagate directly as PostgresError.
    class BadGeneratedExpr(pg.Table, schema="public"):
        bad_generated_expr_id: pg.Col[int] = pg.pk(default=pg.identity())
        broken: pg.Col[int] = pg.generated()

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (
                pg.Generated(
                    cls.broken,
                    pg.func("nonexistent_fn", cls.bad_generated_expr_id, returns=int),
                ),
            )

    with pytest.raises(pg.PostgresError):
        await pg_db.create_all(BadGeneratedExpr)


async def test_unique_nulls_distinct_and_not_distinct_roundtrip(pg_db: TestDB) -> None:
    class PartnerBadge(pg.Table, schema="public"):
        partner_badge_id: pg.Col[int] = pg.pk(default=pg.identity())
        single_null_code: pg.Col[str | None] = pg.col(
            default=None, unique=True, nulls=pg.enums.UniqueNulls.NOT_DISTINCT
        )
        multi_null_code: pg.Col[str | None] = pg.col(
            default=None, unique=True, nulls=pg.enums.UniqueNulls.DISTINCT
        )
        idx_null_tag: pg.Col[str | None] = pg.col(default=None)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(
                    cls.idx_null_tag,
                    unique=True,
                    nulls=pg.enums.UniqueNulls.NOT_DISTINCT,
                ),
            )

    await pg_db.create_all(PartnerBadge)

    # First NULL row succeeds for both NOT_DISTINCT and DISTINCT columns.
    await pg_db.execute(
        pg.insert(PartnerBadge).values(
            PartnerBadge(single_null_code=None, multi_null_code=None, idx_null_tag=None)
        )
    )

    # Second NULL in `single_null_code` (UNIQUE NULLS NOT DISTINCT) is rejected by Postgres.
    with pytest.raises(pg.UniqueViolationError):
        await pg_db.execute(
            pg.insert(PartnerBadge).values(
                PartnerBadge(single_null_code=None, multi_null_code=None, idx_null_tag="t1")
            )
        )

    # Second NULL in `idx_null_tag` (unique index NULLS NOT DISTINCT) is also rejected.
    with pytest.raises(pg.UniqueViolationError):
        await pg_db.execute(
            pg.insert(PartnerBadge).values(
                PartnerBadge(single_null_code="s1", multi_null_code=None, idx_null_tag=None)
            )
        )

    # Second NULL in `multi_null_code` (UNIQUE NULLS DISTINCT) succeeds cleanly.
    await pg_db.execute(
        pg.insert(PartnerBadge).values(
            PartnerBadge(single_null_code="s2", multi_null_code=None, idx_null_tag="t2")
        )
    )

    # Catalog introspection preserves `nulls_not_distinct` with zero migration drift.
    live = await pgm.introspect_schema(pg_db, pg_db.schema)
    desired = pgm.snapshot_from_tables(PartnerBadge, schema=pg_db.schema)
    assert pgm.diff_snapshots(live, desired) == ()
    tbl = live.tables["partner_badge"]
    uq_by_cols = {u.columns: u.nulls_not_distinct for u in tbl.unique_constraints}
    assert uq_by_cols[("single_null_code",)] is True
    assert uq_by_cols[("multi_null_code",)] is False
    idx_by_cols = {i.columns: i.nulls_not_distinct for i in tbl.indexes}
    assert idx_by_cols[("idx_null_tag",)] is True


async def test_rate_temporal_unique_rejects_overlapping_prices(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    lisbon = seed.dormitories[0]
    overlapping = Rate(
        dormitory_id=lisbon.dormitory_id,
        room_category_type_id=RoomCategory.PENTHOUSE,
        valid_during=Range(lower=date(2026, 5, 20), upper=date(2026, 6, 10)),
        nightly_price=Decimal("299.00"),
    )
    with pytest.raises(pg.ExclusionViolationError):
        await dorm_db.execute(pg.insert(Rate).values(overlapping))

    june = Rate(
        dormitory_id=lisbon.dormitory_id,
        room_category_type_id=RoomCategory.PENTHOUSE,
        valid_during=Range(lower=date(2026, 6, 1), upper=date(2026, 7, 1)),
        nightly_price=Decimal("260.00"),
    )
    await dorm_db.execute(pg.insert(Rate).values(june))
    prices = await dorm_db.all(
        pg.select(Rate)
        .columns(Rate.nightly_price)
        .where(
            (Rate.dormitory_id == lisbon.dormitory_id)
            & (Rate.room_category_type_id == RoomCategory.PENTHOUSE)
        )
        .order_by(Rate.valid_during.asc())
    )
    assert prices == [(Decimal("240.00"),), (Decimal("260.00"),)]

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pg
from pgdorm import Range
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.features.pg18.schema import Order, Reservation


async def test_uuidv7_virtual_generated_and_returning_old_new(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    await pg_db.create_all(Order)

    # Client-generated UUIDv7 is already populated before touching Postgres!
    draft = Order(subtotal=Decimal("100.00"))
    assert draft.correlation_id.version == 7

    created = await pg_db.one(
        pg.insert(Order).values(draft).returning(Order).tag("pg18.insert_order")
    )
    assert created.order_id.version == 7
    assert created.correlation_id == draft.correlation_id
    assert created == pg_snapshot(name="created_order")

    # Attempting to write to a VIRTUAL generated column fails fast in Python
    with pytest.raises(ValueError, match="generated column"):
        pg.update(Order).set(total=Decimal("999.00"))

    # PG 18 RETURNING OLD & NEW computes before/after deltas in 1 statement with zero triggers!
    delta = await pg_db.one(
        pg.update(Order)
        .set(subtotal=Decimal("250.00"))
        .where(Order.order_id == created.order_id)
        .returning(
            Order.order_id,
            pg.old(Order.subtotal),
            pg.new(Order.subtotal),
            pg.old(Order.total),
            pg.new(Order.total),
        )
        .tag("pg18.update_order_returning_old_new")
    )
    assert delta == pg_snapshot(name="order_update_old_new")


async def test_temporal_without_overlaps_and_range_codec(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Reservation)

    jan_slot = Range(
        lower=datetime(2026, 1, 10, 14, 0, tzinfo=UTC),
        upper=datetime(2026, 1, 12, 11, 0, tzinfo=UTC),
    )
    adjacent_slot = Range(
        lower=datetime(2026, 1, 12, 11, 0, tzinfo=UTC),
        upper=datetime(2026, 1, 15, 11, 0, tzinfo=UTC),
    )
    overlapping_slot = Range(
        lower=datetime(2026, 1, 11, 12, 0, tzinfo=UTC),
        upper=datetime(2026, 1, 13, 12, 0, tzinfo=UTC),
    )

    r1 = await pg_db.one(
        pg.insert(Reservation)
        .values(Reservation(room_id=101, during=jan_slot, guest="Alice"))
        .returning(Reservation)
    )
    # Adjacent (non-overlapping) half-open range succeeds!
    r2 = await pg_db.one(
        pg.insert(Reservation)
        .values(Reservation(room_id=101, during=adjacent_slot, guest="Bob"))
        .returning(Reservation)
    )
    assert [r1, r2] == pg_snapshot(name="non_overlapping_reservations")

    # Overlapping range for the same room is rejected natively by PG 18 WITHOUT OVERLAPS PK!
    with pytest.raises(pg.ExclusionViolationError) as exc_info:
        await pg_db.one(
            pg.insert(Reservation)
            .values(Reservation(room_id=101, during=overlapping_slot, guest="Eve"))
            .returning(Reservation)
        )
    tpk_name = Reservation.__pg_resolved_temporal__[0].name
    assert tpk_name is not None
    assert exc_info.value.sqlstate == "23P01"
    assert exc_info.value.constraint == tpk_name

    # Range overlap query (`&&`) hits the PG 18 temporal GiST PK index!
    q_overlap = (
        pg.select(Reservation)
        .where((Reservation.room_id == 101) & Reservation.during.overlaps(overlapping_slot))
        .tag("pg18.find_overlapping_reservations")
    )
    hits = await pg_db.all(q_overlap)
    assert [h.guest for h in hits] == ["Alice", "Bob"]

    plan_overlap = await pg_db.explain(q_overlap, disable_seqscan=True)
    plan_overlap.assert_no_seq_scan()
    plan_overlap.assert_uses_index(tpk_name)

    q_upd_old_new = (
        pg.update(Order)
        .set(subtotal=Decimal("250.00"))
        .where(Order.order_id == pg.new_uuidv7())
        .returning(pg.old(Order.total), pg.new(Order.total))
        .tag("pg18.update_order_returning_old_new")
    )
    await pg_db.create_all(Order)
    assert await pg_db.explain(q_upd_old_new, disable_seqscan=True) is not None


async def test_create_all_gist_extension_hint_and_error_passthrough(pg_db: TestDB) -> None:
    # A column type without a GiST opclass (text[] has none in btree_gist) triggers PG 42704
    # on `access method "gist"`, exercising the actionable btree_gist hint in create_all().
    class ArrayTemporalSlot(pg.Table):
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
    class BadGeneratedExpr(pg.Table):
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

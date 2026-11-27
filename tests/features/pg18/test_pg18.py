from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
from pgdorm import Range
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.features.pg18.schema import Order, Reservation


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
    assert exc_info.value.sqlstate == "23P01"
    assert exc_info.value.constraint == "reservation_pkey"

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
    plan_overlap.assert_uses_index("reservation_pkey")

    q_upd_old_new = (
        pg.update(Order)
        .set(subtotal=Decimal("250.00"))
        .where(Order.order_id == pg.new_uuidv7())
        .returning(pg.old(Order.total), pg.new(Order.total))
        .tag("pg18.update_order_returning_old_new")
    )
    await pg_db.create_all(Order)
    plan_upd = await pg_db.explain(q_upd_old_new, disable_seqscan=True)

    if pg_info.major_version == 18:
        assert plan_overlap == pg_snapshot(name="plan_overlapping_reservations")
        readme_md, schema_svg = render_scenario_readme(
            title="PostgreSQL 18 — `uuidv7()`, `VIRTUAL` Columns, `RETURNING OLD/NEW` & Temporal",
            overview=(
                "Exercises PostgreSQL 18 native features: server & client monotonic `uuidv7()`, "
                "zero-storage `VIRTUAL` generated columns, `RETURNING OLD` / `NEW` deltas, "
                "`TSTZRANGE` binary codecs, and `PRIMARY KEY (room_id, during WITHOUT OVERLAPS)`."
            ),
            tables=[Order, Reservation],
            records=[
                SpecRecord(
                    test_name="update_order_returning_old_new",
                    sql=plan_upd.sql,
                    rtts=1,
                    plan_summary=plan_upd.summary(),
                ),
                SpecRecord(
                    test_name="find_overlapping_reservations",
                    sql=plan_overlap.sql,
                    rtts=1,
                    plan_summary=plan_overlap.summary(),
                ),
            ],
            test_file="test_pg18.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )

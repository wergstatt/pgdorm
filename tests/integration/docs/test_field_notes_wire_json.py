"""Live PostgreSQL 18 verification for Field Note 5 (Wire Slots, JSON Modes & Concierge Search)."""

import json
from decimal import Decimal

import pyarrow as pa
import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Guest,
    GuestReview,
    GuestReviewArchive,
    LoyaltyTierType,
    SpeciesType,
)


@pytest.mark.pg("==18")
async def test_field_note_wire_slots_json_modes_and_concierge_search(pg_db: TestDB) -> None:
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest, GuestReview, GuestReviewArchive)
    jumbo, pip = await pg_db.all(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="jumbo@savanna.org",
                    first_name="Jumbo",
                    last_name="Kalahari",
                    peanut_points=1200,
                ),
                Guest(
                    email="pip@borneo.org",
                    first_name="Pip",
                    last_name="Kinabatangan",
                    peanut_points=150,
                ),
            ],
        ).returning(Guest)
    )
    await pg_db.execute(
        pg.insert_many(
            GuestReview,
            [
                GuestReview(
                    guest_id=jumbo.guest_id,
                    title="VIP Mud Spa Request",
                    body="Prefers warm mud spa session and roasted peanuts after check-in.",
                    score=Decimal("250.00"),
                    meta={"vip": True, "wing": "penthouse"},
                ),
                GuestReview(
                    guest_id=pip.guest_id,
                    title="Late Arrival",
                    body="Arriving on the midnight ferry from Lisbon.",
                    score=Decimal("50.00"),
                    meta={"vip": False, "wing": "pod"},
                ),
            ],
        )
    )

    # 1. Direct Slot Hydration vs. Columnar Arrow COPY in 1 RTT each.
    async with pg_db.trace() as tr_slots:
        guests = await pg_db.all(pg.select(Guest).order_by(Guest.guest_id.asc()))
    assert tr_slots.rtts == 1
    assert len(guests) == 2
    assert not any(hasattr(g, "__dict__") for g in guests)

    arrow_tbl = pa.table(
        await pg_db.copy_to_arrow(
            pg.select(Guest).columns(Guest.guest_id, Guest.first_name, Guest.peanut_points)
        )
    )
    assert arrow_tbl.num_rows == 2
    assert arrow_tbl.num_columns == 3

    # 2. Wire JSON Transcoding (JsonMode.CLIENT) vs. Server JSON Aggregation (JsonMode.SERVER).
    q_notes = (
        pg.select(GuestReview)
        .columns(GuestReview.title, GuestReview.score)
        .order_by(GuestReview.guest_review_id.asc())
    )
    async with pg_db.trace() as tr_client:
        client_bytes = await pg_db.json(q_notes, mode=pg.enums.JsonMode.CLIENT)
    async with pg_db.trace() as tr_server:
        server_bytes = await pg_db.json(q_notes, mode=pg.enums.JsonMode.SERVER)
    assert tr_client.rtts == 1
    assert tr_server.rtts == 1
    assert json.loads(client_bytes)[0]["score"] == "250.00"
    assert Decimal(str(json.loads(server_bytes)[0]["score"])) == Decimal("250.00")

    # 3. Full-text search + jsonpath filter + 1-RTT INSERT ... SELECT archival.
    query_ts = pg.websearch_to_tsquery("mud spa OR peanuts", config="english")
    body_vec = pg.to_tsvector(GuestReview.body, config="english")
    async with pg_db.trace() as tr_fts:
        matches = await pg_db.all(
            pg.select(GuestReview)
            .columns(GuestReview.title, pg.ts_rank(body_vec, query_ts).alias("rank"))
            .where(
                body_vec.ts_match(query_ts)
                & pg.jsonb_path_exists(GuestReview.meta, "$.vip ? (@ == true)")
            )
            .order_by(pg.ts_rank(body_vec, query_ts).desc())
        )
    assert tr_fts.rtts == 1
    assert len(matches) == 1
    assert matches[0][0] == "VIP Mud Spa Request"
    assert matches[0][1] > 0.0

    src = (
        pg.select(GuestReview)
        .columns(
            GuestReview.guest_id,
            GuestReview.title,
            GuestReview.score,
        )
        .where(GuestReview.score >= Decimal("100.00"))
    )
    async with pg_db.trace() as tr_arch:
        archived = await pg_db.all(
            pg.insert(GuestReviewArchive)
            .from_select(
                src,
                columns=(
                    GuestReviewArchive.guest_id,
                    GuestReviewArchive.title,
                    GuestReviewArchive.score,
                ),
            )
            .returning(GuestReviewArchive.title)
        )
    assert tr_arch.rtts == 1
    assert archived == [("VIP Mud Spa Request",)]

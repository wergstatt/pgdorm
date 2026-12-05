"""Live PostgreSQL 18 verification for Field Note 5 (Wire Slots, JSON Modes & Concierge Search)."""

import json
from decimal import Decimal

import pyarrow as pa
import pytest

import pgdorm as pg
from pgdorm import Col
from pgdorm.testing import TestDB


class FnGuest(pg.Table, schema="public"):
    fn_guest_id: Col[int] = pg.pk(default=pg.identity())
    first_name: Col[str] = pg.col()
    peanut_points: Col[int] = pg.col(default=0)


class FnConciergeNote(pg.Table, schema="public"):
    fn_concierge_note_id: Col[int] = pg.pk(default=pg.identity())
    fn_guest_id: Col[int] = pg.fk(FnGuest.fn_guest_id, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str] = pg.col()
    body: Col[str] = pg.col()
    credit_limit: Col[Decimal] = pg.col()
    meta: Col[pg.Jsonb[pg.JsonObject]] = pg.col()


class FnConciergeArchive(pg.Table, schema="public"):
    fn_concierge_archive_id: Col[int] = pg.pk(default=pg.identity())
    fn_guest_id: Col[int] = pg.fk(FnGuest.fn_guest_id, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str] = pg.col()
    credit_limit: Col[Decimal] = pg.col()


@pytest.mark.pg("==18")
async def test_field_note_wire_slots_json_modes_and_concierge_search(pg_db: TestDB) -> None:
    await pg_db.create_all(FnGuest, FnConciergeNote, FnConciergeArchive)
    jumbo, pip = await pg_db.all(
        pg.insert_many(
            FnGuest,
            [
                FnGuest(first_name="Jumbo", peanut_points=1200),
                FnGuest(first_name="Pip", peanut_points=150),
            ],
        ).returning(FnGuest)
    )
    await pg_db.execute(
        pg.insert_many(
            FnConciergeNote,
            [
                FnConciergeNote(
                    fn_guest_id=jumbo.fn_guest_id,
                    title="VIP Mud Spa Request",
                    body="Prefers warm mud spa session and roasted peanuts after check-in.",
                    credit_limit=Decimal("250.00"),
                    meta={"vip": True, "wing": "penthouse"},
                ),
                FnConciergeNote(
                    fn_guest_id=pip.fn_guest_id,
                    title="Late Arrival",
                    body="Arriving on the midnight ferry from Lisbon.",
                    credit_limit=Decimal("50.00"),
                    meta={"vip": False, "wing": "pod"},
                ),
            ],
        )
    )

    # 1. Direct Slot Hydration vs. Columnar Arrow COPY in 1 RTT each.
    async with pg_db.trace() as tr_slots:
        guests = await pg_db.all(pg.select(FnGuest).order_by(FnGuest.fn_guest_id.asc()))
    assert tr_slots.rtts == 1
    assert len(guests) == 2
    assert not any(hasattr(g, "__dict__") for g in guests)

    arrow_tbl = pa.table(
        await pg_db.copy_to_arrow(
            pg.select(FnGuest).columns(
                FnGuest.fn_guest_id, FnGuest.first_name, FnGuest.peanut_points
            )
        )
    )
    assert arrow_tbl.num_rows == 2
    assert arrow_tbl.num_columns == 3

    # 2. Wire JSON Transcoding (JsonMode.CLIENT) vs. Server JSON Aggregation (JsonMode.SERVER).
    q_notes = (
        pg.select(FnConciergeNote)
        .columns(FnConciergeNote.title, FnConciergeNote.credit_limit)
        .order_by(FnConciergeNote.fn_concierge_note_id.asc())
    )
    async with pg_db.trace() as tr_client:
        client_bytes = await pg_db.json(q_notes, mode=pg.enums.JsonMode.CLIENT)
    async with pg_db.trace() as tr_server:
        server_bytes = await pg_db.json(q_notes, mode=pg.enums.JsonMode.SERVER)
    assert tr_client.rtts == 1
    assert tr_server.rtts == 1
    assert json.loads(client_bytes)[0]["credit_limit"] == "250.00"
    assert Decimal(str(json.loads(server_bytes)[0]["credit_limit"])) == Decimal("250.00")

    # 3. Full-text search + jsonpath filter + 1-RTT INSERT ... SELECT archival.
    query_ts = pg.websearch_to_tsquery("mud spa OR peanuts", config="english")
    body_vec = pg.to_tsvector(FnConciergeNote.body, config="english")
    async with pg_db.trace() as tr_fts:
        matches = await pg_db.all(
            pg.select(FnConciergeNote)
            .columns(FnConciergeNote.title, pg.ts_rank(body_vec, query_ts).alias("rank"))
            .where(
                body_vec.ts_match(query_ts)
                & pg.jsonb_path_exists(FnConciergeNote.meta, "$.vip ? (@ == true)")
            )
            .order_by(pg.ts_rank(body_vec, query_ts).desc())
        )
    assert tr_fts.rtts == 1
    assert len(matches) == 1
    assert matches[0][0] == "VIP Mud Spa Request"
    assert matches[0][1] > 0.0

    src = (
        pg.select(FnConciergeNote)
        .columns(
            FnConciergeNote.fn_guest_id,
            FnConciergeNote.title,
            FnConciergeNote.credit_limit,
        )
        .where(FnConciergeNote.credit_limit >= Decimal("100.00"))
    )
    async with pg_db.trace() as tr_arch:
        archived = await pg_db.all(
            pg.insert(FnConciergeArchive).from_select(src).returning(FnConciergeArchive.title)
        )
    assert tr_arch.rtts == 1
    assert archived == [("VIP Mud Spa Request",)]

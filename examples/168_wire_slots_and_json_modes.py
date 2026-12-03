# Direct Slot Hydration, Client vs. Server JSON Modes, Concierge FTS/JSONPath & INSERT ... SELECT.

import asyncio
import json
from decimal import Decimal

import pyarrow as pa

import pgdorm as pg
from _seed import seed_lisbon_dorm
from pgdorm import Col
from schema import ACT1_TABLES, DATABASE_URL, Guest, LoyaltyTier, StayPreferences

SCHEMA = "ex_wire_slots_and_json_modes"


class ConciergeNote(pg.Table):
    concierge_note_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest.guest_id, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str] = pg.col()
    body: Col[str] = pg.col()
    credit_limit: Col[Decimal] = pg.col()
    meta: Col[pg.Jsonb[pg.JsonObject]] = pg.col()


class ConciergeArchive(pg.Table):
    concierge_archive_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest.guest_id, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str] = pg.col()
    credit_limit: Col[Decimal] = pg.col()


async def slot_hydration_vs_columnar_arrow(pool: pg.Pool) -> None:
    # 1. Direct Slot Hydration: Rust decodes PG v3 binary DataRow frames directly into
    #    __slots__ descriptors (zero __dict__, ~380 B/row, 1 RTT).
    async with pool.trace() as tr_slots:
        guests = await pool.all(pg.select(Guest).order_by(Guest.guest_id.asc()))
    has_dict = any(hasattr(g, "__dict__") for g in guests)
    print(f"slots ({tr_slots.rtts} RTT, __dict__={has_dict}): {len(guests)} guests")
    # => slots (1 RTT, __dict__=False): 5 guests

    # 2. Zero-copy Columnar Arrow: COPY (...) TO STDOUT stays columnar for Polars/DuckDB.
    table = pa.table(
        await pool.copy_to_arrow(
            pg.select(Guest).columns(Guest.guest_id, Guest.first_name, Guest.peanut_points)
        )
    )
    print(f"arrow (COPY): {table.num_rows} rows x {table.num_columns} cols")
    # => arrow (COPY): 5 rows x 3 cols


async def client_vs_server_json_modes(pool: pg.Pool) -> None:
    q = (
        pg.select(ConciergeNote)
        .columns(ConciergeNote.title, ConciergeNote.credit_limit)
        .order_by(ConciergeNote.concierge_note_id.asc())
    )

    # Wire JSON Transcoding (JsonMode.CLIENT, default): compact binary wire, exact string Decimal.
    async with pool.trace() as tr_client:
        client_bytes = await pool.json(q, mode=pg.enums.JsonMode.CLIENT)

    # Server JSON Aggregation (JsonMode.SERVER): PG emits COALESCE(json_agg(row_to_json(..)), '[]').
    async with pool.trace() as tr_server:
        server_bytes = await pool.json(q, mode=pg.enums.JsonMode.SERVER)

    client_first = json.loads(client_bytes)[0]
    server_first = json.loads(server_bytes)[0]
    print(
        f"client ({tr_client.rtts} RTT, limit={client_first['credit_limit']!r}) vs "
        f"server ({tr_server.rtts} RTT, limit={server_first['credit_limit']!r})"
    )
    # => client (1 RTT, limit='250.00') vs server (1 RTT, limit=250.0)


async def concierge_search_and_archival(pool: pg.Pool) -> None:
    # 1. Full-text search + jsonpath metadata filter in 1 RTT.
    query_ts = pg.websearch_to_tsquery("mud spa OR peanuts", config="english")
    body_vec = pg.to_tsvector(ConciergeNote.body, config="english")
    async with pool.trace() as tr_search:
        matches = await pool.all(
            pg.select(ConciergeNote)
            .columns(ConciergeNote.title, pg.ts_rank(body_vec, query_ts).alias("rank"))
            .where(
                body_vec.ts_match(query_ts)
                & pg.jsonb_path_exists(ConciergeNote.meta, "$.vip ? (@ == true)")
            )
            .order_by(pg.ts_rank(body_vec, query_ts).desc())
        )
    print(f"search ({tr_search.rtts} RTT): {[title for title, _rank in matches]}")
    # => search (1 RTT): ['VIP Mud Spa Request']

    # 2. 1-RTT archival via INSERT ... SELECT.
    src = (
        pg.select(ConciergeNote)
        .columns(ConciergeNote.guest_id, ConciergeNote.title, ConciergeNote.credit_limit)
        .where(ConciergeNote.credit_limit >= Decimal("100.00"))
    )
    async with pool.trace() as tr_arch:
        archived = await pool.all(
            pg.insert(ConciergeArchive).from_select(src).returning(ConciergeArchive.title)
        )
    print(f"archived ({tr_arch.rtts} RTT): {archived}")
    # => archived (1 RTT): [('VIP Mud Spa Request',)]


async def run(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES, ConciergeNote, ConciergeArchive)
    await seed_lisbon_dorm(pool)
    jumbo, pip = await pool.all(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="jumbo@herd.example",
                    first_name="Jumbo",
                    last_name="Kalahari",
                    loyalty_tier=LoyaltyTier.MATRIARCH,
                    peanut_points=1200,
                    preferences=StayPreferences(mud_bath_access=True, extra_peanuts=True),
                ),
                Guest(
                    email="pip@herd.example",
                    first_name="Pip",
                    last_name="Kinabatangan",
                    peanut_points=150,
                ),
            ],
        ).returning(Guest)
    )
    await pool.execute(
        pg.insert_many(
            ConciergeNote,
            [
                ConciergeNote(
                    guest_id=jumbo.guest_id,
                    title="VIP Mud Spa Request",
                    body="Prefers warm mud spa session and roasted peanuts after check-in.",
                    credit_limit=Decimal("250.00"),
                    meta={"vip": True, "wing": "penthouse"},
                ),
                ConciergeNote(
                    guest_id=pip.guest_id,
                    title="Late Arrival",
                    body="Arriving on the midnight ferry from Lisbon.",
                    credit_limit=Decimal("50.00"),
                    meta={"vip": False, "wing": "pod"},
                ),
            ],
        )
    )
    await slot_hydration_vs_columnar_arrow(pool)
    await client_vs_server_json_modes(pool)
    await concierge_search_and_archival(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

# Direct Slot Hydration, Client vs. Server JSON Modes, Concierge FTS & INSERT ... SELECT.

import asyncio
import json
from dataclasses import dataclass
from decimal import Decimal

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Guest,
    GuestReview,
    GuestReviewArchive,
    LoyaltyTier,
)

SCHEMA = "ex_wire_slots_and_json_modes"


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestBadgeRow:
    guest_id: int
    first_name: str
    peanut_points: int


async def slot_hydration_and_compact_models(pool: pg.Pool) -> None:
    # 1. Direct Slot Hydration: Rust decodes PG v3 binary DataRow frames directly into
    #    __slots__ descriptors (zero __dict__, ~380 B/row, 1 RTT).
    async with pool.trace() as tr_slots:
        guests = await pool.all(pg.select(Guest).order_by(Guest.guest_id.asc()))
    has_dict = any(hasattr(g, "__dict__") for g in guests)
    print(f"slots ({tr_slots.rtts} RTT, __dict__={has_dict}): {len(guests)} guests")
    # => slots (1 RTT, __dict__=False): 5 guests

    # 2. Narrow __slots__ dataclass projection hydrates only the columns needed in 1 RTT.
    async with pool.trace() as tr_dto:
        badges = await pool.all(pg.select(Guest).order_by(Guest.guest_id.asc()).into(GuestBadgeRow))
    print(f"dto ({tr_dto.rtts} RTT): {len(badges)} rows x 3 cols")
    # => dto (1 RTT): 5 rows x 3 cols


async def client_vs_server_json_modes(pool: pg.Pool) -> None:
    q = (
        pg.select(GuestReview)
        .columns(GuestReview.title, GuestReview.score)
        .order_by(GuestReview.guest_review_id.asc())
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
        f"client ({tr_client.rtts} RTT, score={client_first['score']!r}) vs "
        f"server ({tr_server.rtts} RTT, score={server_first['score']!r})"
    )
    # => client (1 RTT, score='95.00') vs server (1 RTT, score=95.0)


async def concierge_search_and_archival(pool: pg.Pool) -> None:
    # 1. Full-text search + relational featured filter in 1 RTT.
    query_ts = pg.websearch_to_tsquery("mud spa OR peanuts", config="english")
    body_vec = pg.to_tsvector(GuestReview.body, config="english")
    async with pool.trace() as tr_search:
        matches = await pool.all(
            pg.select(GuestReview)
            .columns(GuestReview.title, pg.ts_rank(body_vec, query_ts).alias("rank"))
            .where(body_vec.ts_match(query_ts) & GuestReview.featured.is_true())
            .order_by(pg.ts_rank(body_vec, query_ts).desc())
        )
    print(f"search ({tr_search.rtts} RTT): {[title for title, _rank in matches]}")
    # => search (1 RTT): ['VIP Mud Spa Request']

    # 2. 1-RTT archival via INSERT ... SELECT.
    src = (
        pg.select(GuestReview)
        .columns(GuestReview.guest_id, GuestReview.title, GuestReview.score)
        .where(GuestReview.score >= Decimal("80.00"))
    )
    async with pool.trace() as tr_arch:
        archived = await pool.all(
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
    print(f"archived ({tr_arch.rtts} RTT): {archived}")
    # => archived (1 RTT): [('VIP Mud Spa Request',)]


async def setup(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES, GuestReview, GuestReviewArchive)
    await seed_lisbon_dorm(pool)
    jumbo, pip = await pool.all(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="jumbo@herd.example",
                    first_name="Jumbo",
                    last_name="Kalahari",
                    loyalty_tier_type_id=LoyaltyTier.MATRIARCH,
                    peanut_points=1200,
                    mud_bath_access=True,
                    extra_peanuts=True,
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
            GuestReview,
            [
                GuestReview(
                    guest_id=jumbo.guest_id,
                    title="VIP Mud Spa Request",
                    body="Prefers warm mud spa session and roasted peanuts after check-in.",
                    score=Decimal("95.00"),
                    featured=True,
                ),
                GuestReview(
                    guest_id=pip.guest_id,
                    title="Late Arrival",
                    body="Arriving on the midnight ferry from Lisbon.",
                    score=Decimal("60.00"),
                    featured=False,
                ),
            ],
        )
    )


async def run(pool: pg.Pool) -> None:
    await slot_hydration_and_compact_models(pool)
    await client_vs_server_json_modes(pool)
    await concierge_search_and_archival(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

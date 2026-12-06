# Partitioned keycard door events streamed zero-copy between PostgreSQL and Polars via Arrow.

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import polars as pl

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import ACT4_TABLES, DATABASE_URL, DoorEvent, Species

SCHEMA = "ex_arrow_polars_analytics"


async def create_monthly_partitions(pool: pg.Pool) -> None:
    # Attach monthly RANGE partitions for May and June 2026 door scans.
    await pool.create_partition(
        DoorEvent,
        name="door_event_2026_05",
        for_values="FROM ('2026-05-01 00:00:00+00') TO ('2026-06-01 00:00:00+00')",
    )
    await pool.create_partition(
        DoorEvent,
        name="door_event_2026_06",
        for_values="FROM ('2026-06-01 00:00:00+00') TO ('2026-07-01 00:00:00+00')",
    )


async def ingest_door_scans(pool: pg.Pool, dormitory_id: int, room_ids: list[int]) -> None:
    # Columnar ingest directly from Polars via PostgreSQL COPY FROM STDIN (FORMAT binary).
    scans_df = pl.DataFrame(
        {
            "scanned_at": pl.Series(
                [
                    datetime(2026, 5, 14, 22, 10, tzinfo=UTC),
                    datetime(2026, 5, 14, 22, 12, tzinfo=UTC),
                    datetime(2026, 5, 14, 22, 15, tzinfo=UTC),
                    datetime(2026, 6, 2, 7, 30, tzinfo=UTC),
                    datetime(2026, 6, 2, 7, 35, tzinfo=UTC),
                ],
                dtype=pl.Datetime("us", "UTC"),
            ),
            "dormitory_id": pl.Series([dormitory_id] * 5, dtype=pl.Int64),
            "room_id": pl.Series(
                [room_ids[1], room_ids[0], room_ids[1], room_ids[2], room_ids[1]], dtype=pl.Int64
            ),
            "badge_code": ["TRUNK-01", "TRUNK-02", "TRUNK-03", "TRUNK-01", "TRUNK-02"],
            "species_type_id": pl.Series(
                [
                    int(Species.SAVANNA),
                    int(Species.PYGMY),
                    int(Species.MAMMOTH),
                    int(Species.SAVANNA),
                    int(Species.PYGMY),
                ],
                dtype=pl.Int32,
            ),
            "granted": [True, True, False, True, True],
            "weight_kg": [5400.5, 1850.0, 8200.0, 5410.0, 1860.5],
            "tariff_eur": pl.Series(
                [
                    Decimal("120.00"),
                    Decimal("45.00"),
                    Decimal("250.00"),
                    Decimal("120.00"),
                    Decimal("45.00"),
                ],
                dtype=pl.Decimal(10, 2),
            ),
            "tags": [
                ["night_shift", "mud_spa"],
                ["peanut_bar"],
                ["overweight_alert"],
                ["breakfast"],
                ["peanut_bar", "early_bird"],
            ],
        }
    )
    copied = await pool.copy_from_arrow(DoorEvent, scans_df)
    print(f"ingested {copied} keycard scans across 2 monthly partitions")
    # => ingested 5 keycard scans across 2 monthly partitions

    # on_error=CopyOnError.IGNORE silently drops corrupted sensor rows instead of aborting COPY.
    # (Servers that support it also accept CopyOnError.SET_NULL for nullable columns.)
    noisy_feed: Any = pl.DataFrame(
        {
            "scanned_at": ["2026-06-03T08:00:00Z", "not-a-timestamp"],
            "dormitory_id": [dormitory_id, dormitory_id],
            "room_id": [room_ids[0], room_ids[0]],
            "badge_code": ["TRUNK-09", "TRUNK-BAD"],
            "species_type_id": [int(Species.FOREST), int(Species.FOREST)],
            "granted": [True, True],
            "weight_kg": [3200.0, 3100.0],
            "tariff_eur": ["75.00", "75.00"],
            "tags": ["{sensor_ok}", "{sensor_bad}"],
        }
    )
    loaded = await pool.copy_from_arrow(DoorEvent, noisy_feed, on_error=pg.enums.CopyOnError.IGNORE)
    print(f"noisy sensor feed kept {loaded}/2 valid rows")
    # => noisy sensor feed kept 1/2 valid rows


async def analyze_with_polars(pool: pg.Pool, dormitory_id: int) -> None:
    # Parameterized Extended Query -> zero-copy Arrow C Stream (__arrow_c_stream__) -> Polars.
    june_granted = (
        pg.select(DoorEvent)
        .where(
            (DoorEvent.dormitory_id == dormitory_id)
            & (DoorEvent.scanned_at >= datetime(2026, 6, 1, tzinfo=UTC))
            & DoorEvent.granted.is_true()
        )
        .order_by(DoorEvent.scanned_at.asc())
        .tag("examples.arrow_june_scans")
    )
    async with pool.trace() as tr:
        stream = await pool.arrow(june_granted)
    june_df = pl.DataFrame(stream)
    by_species = (
        june_df.group_by("species_type_id")
        .agg(pl.len().alias("scans"), pl.col("weight_kg").mean().alias("avg_kg"))
        .sort("species_type_id")
    )
    print(f"June granted scans: {june_df.height} rows in {tr.rtts} RTT")
    # => June granted scans: 3 rows in 1 RTT
    for row in by_species.iter_rows(named=True):
        name = Species(row["species_type_id"]).name.lower()
        print(f"  {name}: {row['scans']} scan(s), avg {row['avg_kg']:.1f} kg")
        # =>   savanna: 1 scan(s), avg 5410.0 kg
        # =>   forest: 1 scan(s), avg 3200.0 kg
        # =>   pygmy: 1 scan(s), avg 1860.5 kg

    # Bulk export over COPY TO STDOUT (FORMAT binary) in fixed-size RecordBatches.
    export_stream = await pool.copy_to_arrow(
        pg.select(DoorEvent).order_by(DoorEvent.scanned_at.asc()),
        batch_size=3,
    )
    print(
        f"COPY BINARY export: {export_stream.num_rows} rows across "
        f"{export_stream.num_batches} Arrow batches"
    )
    # => COPY BINARY export: 6 rows across 2 Arrow batches
    full_df = pl.DataFrame(export_stream)
    denied = full_df.filter(~pl.col("granted"))["badge_code"].to_list()
    print(f"denied badges: {denied}")
    # => denied badges: ['TRUNK-03']


async def setup(pool: pg.Pool) -> tuple[int, list[int]]:
    await pool.create_all(*ACT4_TABLES)
    dorm, rooms, _ = await seed_lisbon_dorm(pool)
    await create_monthly_partitions(pool)
    return dorm.dormitory_id, [r.room_id for r in rooms]


async def run(pool: pg.Pool, ctx: tuple[int, list[int]]) -> None:
    dorm_id, room_ids = ctx
    await ingest_door_scans(pool, dorm_id, room_ids)
    await analyze_with_polars(pool, dorm_id)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

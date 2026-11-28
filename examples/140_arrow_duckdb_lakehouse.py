# Animal-kingdom Arrow relay: PostgreSQL (Elephant) <-> DuckDB (Duck) <-> Polars (Polar Bear).

import asyncio
import tempfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import duckdb
import polars as pl
import pyarrow as pa

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import ACT4_TABLES, DATABASE_URL, DoorEvent

SCHEMA = "ex_arrow_duckdb_lakehouse"


async def seed_door_events(pool: pg.Pool, dormitory_id: int) -> None:
    await pool.create_partition(
        DoorEvent,
        name="door_event_2026_07",
        for_values="FROM ('2026-07-01 00:00:00+00') TO ('2026-08-01 00:00:00+00')",
    )
    initial_df = pl.DataFrame(
        {
            "scanned_at": pl.Series(
                [
                    datetime(2026, 7, 5, 9, 0, tzinfo=UTC),
                    datetime(2026, 7, 5, 9, 15, tzinfo=UTC),
                    datetime(2026, 7, 5, 10, 0, tzinfo=UTC),
                    datetime(2026, 7, 5, 10, 30, tzinfo=UTC),
                ],
                dtype=pl.Datetime("us", "UTC"),
            ),
            "dormitory_id": pl.Series([dormitory_id] * 4, dtype=pl.Int64),
            "room_number": ["304", "101", "203", "304"],
            "badge_code": ["TRUNK-01", "TRUNK-02", "TRUNK-03", "TRUNK-04"],
            "species_code": ["savanna", "pygmy", "forest", "mammoth"],
            "granted": [True, True, True, True],
            "weight_kg": [5400.0, 1850.0, 3200.0, 8100.0],
            "tariff_eur": pl.Series(
                [Decimal("120.00"), Decimal("45.00"), Decimal("85.00"), Decimal("250.00")],
                dtype=pl.Decimal(10, 2),
            ),
            "tags": [["savanna_wing"], ["bunk"], ["quiet_pod"], ["reinforced"]],
        }
    )
    loaded = await pool.copy_from_arrow(DoorEvent, initial_df)
    print(f"Elephant (PG 18) received {loaded} door scans from Polar Bear (Polars)")
    # => Elephant (PG 18) received 4 door scans from Polar Bear (Polars)


async def relay_through_duckdb_and_polars(pool: pg.Pool, dormitory_id: int) -> None:
    # 1. Elephant -> Duck: consume the one-shot Arrow C Stream zero-copy into an Arrow Table,
    #    then register it directly in DuckDB for repeated SQL + Parquet reads.
    pg_stream = await pool.copy_to_arrow(
        pg.select(DoorEvent).order_by(DoorEvent.scanned_at.asc()),
        batch_size=2,
    )
    events_arrow = pa.table(pg_stream)
    con = duckdb.connect()
    duck_events = con.from_arrow(events_arrow)

    # 2. Duck runs embedded analytical SQL over the Arrow stream with zero Python row hydration.
    report = con.sql(
        """
        SELECT
            species_code,
            COUNT(*) AS scans,
            CAST(ROUND(AVG(weight_kg), 1) AS DOUBLE) AS avg_kg,
            SUM(tariff_eur) AS total_eur
        FROM duck_events
        GROUP BY species_code
        ORDER BY total_eur DESC
        """
    )
    print("DuckDB zero-copy SQL summary:")
    # => DuckDB zero-copy SQL summary:
    for species_code, scans, avg_kg, total_eur in report.fetchall():
        print(f"  {species_code}: {scans} scan(s), {avg_kg} kg, EUR {total_eur}")
        # =>   mammoth: 1 scan(s), 8100.0 kg, EUR 250.00
        # =>   savanna: 1 scan(s), 5400.0 kg, EUR 120.00
        # =>   forest: 1 scan(s), 3200.0 kg, EUR 85.00
        # =>   pygmy: 1 scan(s), 1850.0 kg, EUR 45.00

    # 3. Duck writes Parquet archive & hands a zero-copy Polars DataFrame to the Polar Bear.
    with tempfile.TemporaryDirectory() as tmp:
        parquet_path = Path(tmp) / "july_scans.parquet"
        duck_events.write_parquet(str(parquet_path))
        polar_archive = pl.read_parquet(parquet_path)
        heaviest = polar_archive.sort("weight_kg", descending=True).row(0, named=True)
        print(
            f"Polar Bear inspected Parquet archive: {polar_archive.height} rows, "
            f"heaviest={heaviest['species_code']} ({heaviest['weight_kg']:.0f} kg)"
        )
        # => Polar Bear inspected Parquet archive: 4 rows, heaviest=mammoth (8100 kg)

    # 4. Duck -> Elephant: DuckDB relation implements __arrow_c_stream__, so copy_from_arrow
    #    streams synthetic follow-up scans straight back into PostgreSQL 18 COPY BINARY!
    duck_backfill = con.sql(
        f"""
        SELECT
            TIMESTAMPTZ '2026-07-06 08:00:00+00' AS scanned_at,
            CAST({dormitory_id} AS BIGINT) AS dormitory_id,
            '304' AS room_number,
            'DUCK-AUDIT-1' AS badge_code,
            'pygmy' AS species_code,
            TRUE AS granted,
            1900.0::DOUBLE AS weight_kg,
            CAST(45.00 AS DECIMAL(10, 2)) AS tariff_eur,
            ['duck_audit', 'verified']::VARCHAR[] AS tags
        """
    )
    backfilled = await pool.copy_from_arrow(DoorEvent, duck_backfill)
    (total_rows,) = await pool.one(pg.select(DoorEvent).columns(pg.count()))
    print(f"Duck streamed {backfilled} audit row back to Elephant (total={total_rows})")
    # => Duck streamed 1 audit row back to Elephant (total=5)


async def run(pool: pg.Pool) -> None:
    await pool.create_all(*ACT4_TABLES)
    dorm, _, _ = await seed_lisbon_dorm(pool)
    await seed_door_events(pool, dorm.dormitory_id)
    await relay_through_duckdb_and_polars(pool, dorm.dormitory_id)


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

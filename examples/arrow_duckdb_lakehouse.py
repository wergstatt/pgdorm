# ETL, Lakehouse & Reverse ETL: PostgreSQL <-> Polars <-> DuckDB <-> Parquet over Arrow.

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
from schema import ACT4_TABLES, DATABASE_URL, DoorEvent, Species

SCHEMA = "ex_arrow_duckdb_lakehouse"


async def etl_ingest_from_polars(pool: pg.Pool, dormitory_id: int, room_ids: list[int]) -> None:
    # ETL / EtLT: normalize & type raw scans in Polars, then bulk-load via COPY BINARY.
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
            "room_id": pl.Series(
                [room_ids[1], room_ids[0], room_ids[2], room_ids[1]], dtype=pl.Int64
            ),
            "badge_code": ["TRUNK-01", "TRUNK-02", "TRUNK-03", "TRUNK-04"],
            "species_type_id": pl.Series(
                [
                    int(Species.SAVANNA),
                    int(Species.PYGMY),
                    int(Species.FOREST),
                    int(Species.MAMMOTH),
                ],
                dtype=pl.Int32,
            ),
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
    print(f"ETL ingest: loaded {loaded} door scans from Polars into PostgreSQL")
    # => ETL ingest: loaded 4 door scans from Polars into PostgreSQL


async def lakehouse_audit_and_reverse_etl(pool: pg.Pool, dormitory_id: int, room_id: int) -> None:
    # 1. Extract (PostgreSQL -> Arrow -> DuckDB): decode COPY BINARY in Rust with zero Python
    #    row objects, hand off the Arrow C Stream zero-copy, and register it in DuckDB.
    pg_stream = await pool.copy_to_arrow(
        pg.select(DoorEvent).order_by(DoorEvent.scanned_at.asc()),
        batch_size=2,
    )
    events_arrow = pa.table(pg_stream)
    con = duckdb.connect()
    duck_events = con.from_arrow(events_arrow)

    # 2. Analytical SQL in DuckDB over the in-memory Arrow buffers.
    report = con.sql(
        """
        SELECT
            species_type_id,
            COUNT(*) AS scans,
            CAST(ROUND(AVG(weight_kg), 1) AS DOUBLE) AS avg_kg,
            SUM(tariff_eur) AS total_eur
        FROM duck_events
        GROUP BY species_type_id
        ORDER BY total_eur DESC
        """
    )
    print("DuckDB analytical summary:")
    # => DuckDB analytical summary:
    for species_id, scans, avg_kg, total_eur in report.fetchall():
        species_name = Species(species_id).name.lower()
        print(f"  {species_name}: {scans} scan(s), {avg_kg} kg, EUR {total_eur}")
        # =>   mammoth: 1 scan(s), 8100.0 kg, EUR 250.00
        # =>   savanna: 1 scan(s), 5400.0 kg, EUR 120.00
        # =>   forest: 1 scan(s), 3200.0 kg, EUR 85.00
        # =>   pygmy: 1 scan(s), 1850.0 kg, EUR 45.00

    # 3. Lakehouse archive: write Parquet from DuckDB and verify it in Polars.
    with tempfile.TemporaryDirectory() as tmp:
        parquet_path = Path(tmp) / "july_scans.parquet"
        duck_events.write_parquet(str(parquet_path))
        archive_df = pl.read_parquet(parquet_path)
        heaviest = archive_df.sort("weight_kg", descending=True).row(0, named=True)
        heaviest_name = Species(heaviest["species_type_id"]).name.lower()
        print(
            f"Parquet archive verified in Polars: {archive_df.height} rows, "
            f"heaviest={heaviest_name} ({heaviest['weight_kg']:.0f} kg)"
        )
        # => Parquet archive verified in Polars: 4 rows, heaviest=mammoth (8100 kg)

    # 4. Reverse ETL (DuckDB -> PostgreSQL): DuckDB relations implement __arrow_c_stream__, so
    #    copy_from_arrow writes curated analytical outputs straight back via COPY BINARY.
    curated_backfill = con.sql(
        f"""
        SELECT
            TIMESTAMPTZ '2026-07-06 08:00:00+00' AS scanned_at,
            CAST({dormitory_id} AS BIGINT) AS dormitory_id,
            CAST({room_id} AS BIGINT) AS room_id,
            'AUDIT-SYNC-1' AS badge_code,
            CAST({int(Species.PYGMY)} AS INTEGER) AS species_type_id,
            TRUE AS granted,
            1900.0::DOUBLE AS weight_kg,
            CAST(45.00 AS DECIMAL(10, 2)) AS tariff_eur,
            ['reverse_etl', 'verified']::VARCHAR[] AS tags
        """
    )
    written = await pool.copy_from_arrow(DoorEvent, curated_backfill)
    (total_rows,) = await pool.one(pg.select(DoorEvent).columns(pg.count()))
    print(
        f"Reverse ETL: wrote {written} audited row from DuckDB back to PostgreSQL "
        f"(total={total_rows})"
    )
    # => Reverse ETL: wrote 1 audited row from DuckDB back to PostgreSQL (total=5)


async def setup(pool: pg.Pool) -> tuple[int, list[int]]:
    await pool.create_all(*ACT4_TABLES)
    dorm, rooms, _ = await seed_lisbon_dorm(pool)
    await pool.create_partition(
        DoorEvent,
        name="door_event_2026_07",
        for_values="FROM ('2026-07-01 00:00:00+00') TO ('2026-08-01 00:00:00+00')",
    )
    return dorm.dormitory_id, [r.room_id for r in rooms]


async def run(pool: pg.Pool, ctx: tuple[int, list[int]]) -> None:
    dorm_id, room_ids = ctx
    await etl_ingest_from_polars(pool, dorm_id, room_ids)
    await lakehouse_audit_and_reverse_etl(pool, dorm_id, room_ids[1])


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

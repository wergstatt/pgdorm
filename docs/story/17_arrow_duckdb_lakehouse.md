# Chapter 17 — The Ducks Audit the Dorm

<!-- dorm:hero -->
**Act IV · Chapter 17** · 🕛 Month 6 · Tuesday 10:00 · ⏱ 7 min read · 🥜🥜🥜◌◌

`__arrow_c_stream__` · `DuckDB` · `Parquet` · `Polars`

▶ Run it yourself: [`examples/140_arrow_duckdb_lakehouse.py`](../../examples/140_arrow_duckdb_lakehouse.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=arctic -->
> *Month 6, Tuesday 10:00. A brisk flock of Ducks waddles in wearing clipboards and carrying an embedded analytical engine in their pockets.*
>
> **🦆 Duck (happy):** Quack! We're here to audit July's door scans in DuckDB, write a Parquet archive for the Polar Bears, and send our verified audit entry back to the Elephant!
>
> **🐼 Panda (smug):** Better fire up an ETL pipeline! Dump PostgreSQL to CSV, upload CSV to S3, parse CSV in DuckDB, export CSV again, and write a Python loader!
>
> **🐻‍❄️ Polar Bear (smug):** Or pass one Arrow pointer. Elephant → Duck → Parquet → Polar Bear → Duck → Elephant. Zero CSVs.

## The mission

Modern Python data engineering lives across three animals: **PostgreSQL** (the Elephant — transactional source of truth), **DuckDB** (the Duck — embedded analytical SQL & Parquet), and **Polars** (the Polar Bear — fast DataFrame transforms). Because all three speak the **Apache Arrow C Stream (`__arrow_c_stream__`)**, Maya builds a zero-CSV animal-kingdom relay:

1. **Polar Bear → Elephant:** load July's initial door scans from Polars into PostgreSQL via `copy_from_arrow()`,
2. **Elephant → Duck:** decode PostgreSQL's binary `COPY` in Rust into Arrow `RecordBatch`es, hand them off zero-copy to DuckDB, and run embedded SQL aggregations,
3. **Duck → Parquet → Polar Bear:** archive the Arrow table to Parquet and inspect it in Polars,
4. **Duck → Elephant:** send a DuckDB SQL result back into PostgreSQL via `copy_from_arrow()` without Python row objects!

> [!WARNING]
> **🐼 The Panda's plan**
>
> Glue three engines together with CSV files and `pandas.read_csv`. Every hop converts numbers to text and back, silently drops `Decimal(10, 2)` precision into floats, mangles PostgreSQL arrays (`{a,b}`), and burns disk I/O writing temporary files nobody wants.

## 1. The Arrow relay

![Zero-copy Arrow C Stream relay connecting PostgreSQL, DuckDB, Parquet, and Polars without CSV files](../assets/art/diagrams/arrow-relay.svg)

First, the Polar Bears seed four July scans into PostgreSQL's `door_event_2026_07` partition:

<!-- dorm:code arrow_duckdb_lakehouse#seed_door_events -->
```python title="examples/140_arrow_duckdb_lakehouse.py · seed_door_events"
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
```
<!-- /dorm:code -->

## 2. Elephant → Duck → Parquet → Polar Bear → Elephant

Now watch all three engines hand the exact same typed Arrow buffers around — including `Decimal(10, 2)`, UTC timestamps, and `TEXT[]` tag arrays:

<!-- dorm:code arrow_duckdb_lakehouse#relay_through_duckdb_and_polars -->
```python title="examples/140_arrow_duckdb_lakehouse.py · relay_through_duckdb_and_polars" hl_lines="26 29 30 31 32 44"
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
```
<!-- /dorm:code -->

**What just happened**

- `pg_stream = await pool.copy_to_arrow(...)` decodes PostgreSQL binary `COPY` rows in Rust into Arrow `RecordBatch`es; `pa.table(pg_stream)` takes ownership zero-copy via `__arrow_c_stream__` so DuckDB (`con.from_arrow(events_arrow)`) can query it **and** write `july_scans.parquet` from the same memory buffers.
- Polars reads the Parquet archive (`pl.read_parquet(...)`) and immediately spots the heaviest guest (`mammoth`, 8100 kg).
- Best of all, DuckDB's `con.sql(...)` relation **itself** implements `__arrow_c_stream__`! Handing `duck_backfill` straight to `pool.copy_from_arrow(DoorEvent, duck_backfill)` reads DuckDB's Arrow buffers directly in Rust and encodes them to PostgreSQL `COPY BINARY` — bringing the total from 4 rows to 5 with zero intermediate Python row objects.

> [!TIP]
> **🦀 Ferris' basement: why `__arrow_c_stream__` changes Python data plumbing**
>
> The Arrow PyCapsule Interface (`__arrow_c_stream__`) is a tiny C-level protocol supported by `pgdorm`, `polars`, `duckdb`, and `pyarrow`. Instead of every pair of libraries writing custom adapters (or falling back to CSV/JSON), they exchange raw C pointers to columnar memory buffers. `pgdorm` doesn't even require `pyarrow`, `polars`, or `duckdb` as core dependencies — any library implementing the capsule interface works out of the box!

## What PostgreSQL actually received

<!-- dorm:wire arrow_duckdb_lakehouse -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 6 statements in 5 round trips (captured live on PostgreSQL 18)</summary>

```sql
-- ⚙ schema setup (create_all): 21 statements omitted · full transcript in examples/__wire__/arrow_duckdb_lakehouse.sql

-- ── round trip 1 · 2 statements pipelined ──
BEGIN;
INSERT INTO "dormitory" ("region_id", "code", "name", "city", "country", "timezone", "check_in", "check_out", "city_tax", "opened_on")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING "dormitory_id", "region_id", "code", "name", "city", "country", "timezone", "check_in", "check_out", "city_tax", "opened_on";
-- → 1 row

-- ── round trip 2 ──
INSERT INTO "room" ("dormitory_id", "number", "floor", "category", "max_weight_kg", "max_guests", "amenities", "out_of_service")
VALUES
  ($1, $2, $3, $4, $5, $6, $7, $8),
  ($9, $10, $11, $12, $13, $14, $15, $16),
  ($17, $18, $19, $20, $21, $22, $23, $24),
  ($25, $26, $27, $28, $29, $30, $31, $32),
  ($33, $34, $35, $36, $37, $38, $39, $40),
  ($41, $42, $43, $44, $45, $46, $47, $48),
  ($49, $50, $51, $52, $53, $54, $55, $56),
  ($57, $58, $59, $60, $61, $62, $63, $64),
  ($65, $66, $67, $68, $69, $70, $71, $72),
  ($73, $74, $75, $76, $77, $78, $79, $80),
  ($81, $82, $83, $84, $85, $86, $87, $88),
  ($89, $90, $91, $92, $93, $94, $95, $96)
RETURNING "room_id", "dormitory_id", "number", "floor", "category", "max_weight_kg", "max_guests", "amenities", "out_of_service";
-- → 12 rows

-- ── round trip 3 ──
INSERT INTO "guest" ("email", "first_name", "last_name", "species", "phone", "country", "birth_date", "loyalty_tier", "peanut_points", "preferences", "marketing_opt_in")
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord
RETURNING "guest_id", "public_id", "email", "first_name", "last_name", "full_name", "species", "phone", "country", "birth_date", "loyalty_tier", "peanut_points", "preferences", "marketing_opt_in", "created_at";
-- → 3 rows

-- ── round trip 4 ──
COMMIT;

-- ── round trip 5 ──
SELECT COUNT(*)
FROM "door_event";
-- → 1 row
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Loaded Polars DataFrames into PostgreSQL with `copy_from_arrow()`
> - [x] Streamed PostgreSQL binary `COPY` straight into DuckDB via Arrow C Stream
> - [x] Archived zero-copy Arrow tables to Parquet and read them in Polars
> - [x] Streamed a DuckDB query straight back into PostgreSQL (`Duck → Elephant`)

> [!TIP]
> **🧪 Try it yourself**
>
> Add a second row inside `duck_backfill` using `UNION ALL` in DuckDB and re-run the script. Watch `copy_from_arrow` stream both rows back into `door_event_2026_07` in one binary `COPY`.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/arrow/test_arrow.py`](../../tests/integration/arrow/test_arrow.py) (live PostgreSQL 18 test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"LAUNCH DAY! Put a FastAPI booking desk online, add a schema column at peak hour WITHOUT locking out guests, and hand Moby a test suite that catches every regression before it ships!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 16 · The Polar Bears Arrive](16_arrow_polars_analytics.md) | [Act V · Going Live →](act5/index.md) |
<!-- /dorm:nav -->

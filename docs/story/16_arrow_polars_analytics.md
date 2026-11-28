# Act IV · Chapter 16 — Polar Bears Meet the Elephants (Arrow & Polars)

Fast-forward six months. The Lisbon dorm now runs RFID trunk-keycard scanners on every reinforced door — generating millions of scans a month. One chilly morning, a team of visiting **Polar Bears** (Polars) arrives from the Arctic analytics office wanting hourly weight-and-traffic reports by elephant species.

A visiting **Giant Panda** from Legacy Finance suggests exporting CSV files and looping over millions of Python objects — which would burn gigabytes of RAM and keep everyone awake until winter. Instead, Maya lets **Ferris the Rust Crab** in the basement wire PostgreSQL 18 (the **Elephant**) straight to **Polars** (the **Polar Bear**) over the **Apache Arrow C Data Interface (`__arrow_c_stream__`)**:

![Zero-Copy Arrow Pipeline](../assets/arrow_herd.svg)

## Partitioned `DoorEvent` Table

`DoorEvent` is range-partitioned by `scanned_at` (note that PostgreSQL mandates the partition key inside the primary key):

{{schema: DoorEvent}}

## 1. Monthly Range Partitions

{{code: arrow_polars_analytics#create_monthly_partitions}}

## 2. Columnar `COPY BINARY` Ingest & Fault-Tolerant `on_error="ignore"`

`pool.copy_from_arrow(DoorEvent, scans_df)` streams Polars' Arrow RecordBatches straight into PostgreSQL `COPY FROM STDIN (FORMAT binary)` in Rust — including jagged `list[str]` tags, `Decimal(10, 2)` tariffs, and `TIMESTAMPTZ` values, automatically routed into the right monthly partition.

When a flaky door reader emits a corrupted timestamp, `on_error="ignore"` (PG 17/18+) skips only the malformed row instead of aborting the batch (on PG 19+, `pgdorm` also exposes `on_error="set_null"` for nullable columns).

{{code: arrow_polars_analytics#ingest_door_scans}}

## 3. Zero-Copy `pool.arrow()` Queries & Batched `copy_to_arrow()` Exports

- **`await pool.arrow(stmt)`** executes any parameterized `pg.select(...)` in **1 RTT** and decodes PostgreSQL binary `DataRow` frames straight into an Arrow PyCapsule consumed zero-copy by `pl.DataFrame(stream)`.
- **`await pool.copy_to_arrow(..., batch_size=3)`** streams full-table or filtered-column exports over `COPY TO STDOUT (FORMAT binary)` in fixed-size `RecordBatch` chunks.

{{code: arrow_polars_analytics#analyze_with_polars}}

Next up: what happens when the **Ducks (DuckDB)** waddle into the dormitory too? Continue to **[Chapter 17 — When Ducks & Polar Bears Audit the Dorm](17_arrow_duckdb_lakehouse.md)**.

!!! note "Deep Dive"
    See `tests/arrow/README.md` for full columnar edge cases, temp-table `COPY BINARY` staging, and PG 19 `on_error="set_null"` verification.

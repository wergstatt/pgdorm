# Chapter 17 — ETL, Lakehouse & Reverse ETL

<!-- dorm:hero -->
**Path 5 · Chapter 17** · 🕛 Month 6 · Tuesday 10:00 · ⏱ 9 min read · 🥜🥜🥜◌◌

`__arrow_c_stream__` · `ETL / EtLT` · `Reverse ETL` · `DuckDB & Parquet`

▶ Run it yourself: [`examples/157_arrow_duckdb_lakehouse.py`](../../examples/157_arrow_duckdb_lakehouse.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=arctic -->
> *Month 6, Tuesday 10:00. The analytics team walks into the Lisbon office with DuckDB notebooks and a Parquet archive request.*
>
> **🦆 Duck (happy):** We need July's door scans in DuckDB for audit aggregations, a Parquet snapshot for long-term storage, and a clean way to push verified audit rows back into PostgreSQL!
>
> **🐼 Panda (smug):** Easy — build an ETL glue script! Export PostgreSQL to CSV, load CSV into DuckDB, export another CSV, and run a Python row-by-row `INSERT` loop for the write-back!
>
> **🦀 Ferris (smug):** Or pass one Apache Arrow C Stream pointer between PostgreSQL, Polars, and DuckDB. Zero CSV files, zero Python row loops.

## Where `pgdorm` fits: ETL, ELT, EtLT, and Reverse ETL

Most teams treat PostgreSQL as *only* an OLTP backend and bolt brittle CSV scripts or row-by-row loaders onto the side whenever data engineering enters the picture. Because `pgdorm` pairs a Rust PostgreSQL `COPY BINARY` engine with the **Apache Arrow C Stream (`__arrow_c_stream__`)** and 1-RTT `pg_temp` + `MERGE` pipelines, it covers all four modern data-movement paradigms natively:

| Paradigm | Flow | How `pgdorm` runs it |
| :--- | :--- | :--- |
| **ETL** *(Extract → Transform → Load)* | Clean, enrich, and type data in **Polars** or **DuckDB** first, then load into PostgreSQL. | `await pool.copy_from_arrow(Table, df)` streams columnar Arrow buffers straight into PostgreSQL `COPY BINARY` with zero Python row objects. |
| **ELT** *(Extract → Load → Transform)* | Land raw records into PostgreSQL first, then run relational joins, constraints, and upserts inside SQL. | `pipe.stage(TempStage, rows)` + `pg.merge(...)` ([Chapter 13](13_staging_and_merge_import.md)) stages and merges inside PostgreSQL in 1 RTT. |
| **EtLT** *(Extract → light transform → Load → heavy Transform)* | Do fast pre-load normalization (timestamps, decimals, bad-row filtering) in Python/Polars, load fast, and keep business-rule joins in PostgreSQL. | Normalize in Polars (or filter malformed rows with `on_error="ignore"`, [Chapter 16](16_arrow_polars_analytics.md)), bulk-load via `copy_from_arrow()`, then transform with SQL `MERGE` / CTEs. |
| **Reverse ETL** *(Analytics / Lakehouse → Operational PostgreSQL)* | Operationalize analytical outputs — audit rows, fraud flags, customer segments, pricing scores — from **DuckDB / Parquet / Polars** back into live OLTP tables. | Pass a DuckDB relation or Polars DataFrame directly to `pool.copy_from_arrow()` for append-only write-back, or load into a `pg_temp` staging table and `pg.merge()` for transactional upserts. |

In this chapter, Maya wires up a complete **ETL + analytical extract + Parquet archive + Reverse ETL** loop across **PostgreSQL**, **Polars**, and **DuckDB** in ~140 lines of Python — without writing a single CSV or instantiating a single Python row object on the data path.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Glue PostgreSQL, DuckDB, and Polars together with temporary CSV dumps and a hand-rolled parser script. Every hop converts numbers to text and back, silently drops `Decimal(10, 2)` precision into floats, mangles PostgreSQL arrays (`{a,b}`), and burns disk I/O writing temporary files nobody wants.

## 1. Architecture: zero-CSV ETL & Reverse ETL over Arrow

![ETL and Reverse ETL data flow connecting PostgreSQL, Polars, DuckDB, and Parquet over Arrow C Stream without CSV files](../assets/art/diagrams/arrow-relay.svg)

First, an **ETL / EtLT ingest** step prepares a typed Polars DataFrame (`Datetime("us", "UTC")`, `Decimal(10, 2)`, `list[str]`) and loads it into PostgreSQL's `door_event_2026_07` partition via `copy_from_arrow()`:

<!-- dorm:code arrow_duckdb_lakehouse#etl_ingest_from_polars -->
```python title="examples/157_arrow_duckdb_lakehouse.py · etl_ingest_from_polars" hl_lines="44"
async def etl_ingest_from_polars(pool: pg.Pool, dormitory_id: int, room_ids: list[int]) -> None:
    await pool.create_partition(
        DoorEvent,
        name="door_event_2026_07",
        for_values="FROM ('2026-07-01 00:00:00+00') TO ('2026-08-01 00:00:00+00')",
    )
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
```
<!-- /dorm:code -->

## 2. Extract → DuckDB analytics → Parquet archive → Reverse ETL

Next, Maya extracts the partitioned table from PostgreSQL into DuckDB, runs analytical SQL, writes a Parquet snapshot (verified in Polars), and executes a **Reverse ETL** write-back straight from DuckDB into PostgreSQL — preserving `Decimal(10, 2)`, UTC timestamps, and `TEXT[]` tag arrays end to end:

<!-- dorm:code arrow_duckdb_lakehouse#lakehouse_audit_and_reverse_etl -->
```python title="examples/157_arrow_duckdb_lakehouse.py · lakehouse_audit_and_reverse_etl" hl_lines="26 30 31 32 33 46 70"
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
```
<!-- /dorm:code -->

**What just happened**

- **Extract (`PostgreSQL → DuckDB`):** `pool.copy_to_arrow(...)` decodes PostgreSQL binary `COPY` rows in Rust into Arrow `RecordBatch`es with zero Python row objects; `pa.table(pg_stream)` takes ownership zero-copy via `__arrow_c_stream__` so DuckDB (`con.from_arrow(events_arrow)`) can run analytical SQL **and** write `july_scans.parquet` directly over the same columnar memory buffers.
- **Lakehouse verification (`Parquet → Polars`):** Polars reads `july_scans.parquet` directly and validates the archived schema and values (`heaviest=mammoth (8100 kg)`).
- **Reverse ETL (`DuckDB → PostgreSQL`):** DuckDB's `con.sql(...)` relation **itself** implements `__arrow_c_stream__`. Passing `curated_backfill` straight to `pool.copy_from_arrow(DoorEvent, curated_backfill)` reads DuckDB's Arrow buffers in Rust and encodes them to PostgreSQL `COPY FROM STDIN (FORMAT binary)` — bringing `door_event` from 4 rows to 5 with zero intermediate Python dicts or model objects.

> [!TIP]
> **💡 Maya's tip: Reverse ETL upserts vs. append-only loads**
>
> Append-only event/audit tables (like `DoorEvent`) can accept Reverse ETL writes directly via `pool.copy_from_arrow(DoorEvent, duck_relation)`. When your Reverse ETL job updates *existing* operational rows (such as syncing customer churn scores or pricing tiers into `Guest` or `Room`), combine this chapter with [Chapter 13](13_staging_and_merge_import.md): stream the DuckDB/Polars output into a `temp=True` staging table with `tx.copy_from_arrow(Stage, duck_relation)` and apply a single `pg.merge(...).returning(pg.merge_action(), ...)` inside the same transaction.

> [!TIP]
> **🦀 Ferris' basement: why `__arrow_c_stream__` eliminates glue code**
>
> The Arrow PyCapsule Interface (`__arrow_c_stream__`) is a lightweight C-level protocol supported by `pgdorm`, `polars`, `duckdb`, and `pyarrow`. Instead of every pair of libraries writing bespoke adapters (or serializing through CSV/JSON), they exchange raw C pointers to columnar memory buffers. `pgdorm` does not even require `pyarrow`, `polars`, or `duckdb` as core dependencies — any library implementing the Arrow C Stream capsule works out of the box.

## What PostgreSQL actually received

<!-- dorm:wire arrow_duckdb_lakehouse -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 56 statements in 7 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 49 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS housekeeping;
CREATE SCHEMA IF NOT EXISTS front_desk;
CREATE SCHEMA IF NOT EXISTS security;
CREATE OR REPLACE FUNCTION front_desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
COMMENT ON FUNCTION front_desk.immutable_unaccent(TEXT) IS 'unaccent dictionary is pinned to public.unaccent';
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_vjlybvfa PRIMARY KEY (species_type_id),
  CONSTRAINT uq_gctslywg UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_isqnmxfy PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq_wzwrddnw UNIQUE (code)
);
INSERT INTO core.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
);
INSERT INTO core.loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS core.dormitory (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country VARCHAR(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME NOT NULL,
  check_out TIME NOT NULL,
  city_tax NUMERIC(10, 2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL,

  CONSTRAINT pk_urpuwojh PRIMARY KEY (dormitory_id),
  CONSTRAINT uq_ivjxbpoj UNIQUE (code),
  CONSTRAINT fk_hemmicsd FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_injmsxfq
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS housekeeping.room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number VARCHAR(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_firfkjph PRIMARY KEY (room_id),
  CONSTRAINT uq_shlxfdur UNIQUE (dormitory_id, number),
  CONSTRAINT fk_jwckuaya FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_bychcyoy FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500),
  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8)
);
CREATE INDEX IF NOT EXISTS ix_cgjpzwul
  ON housekeeping.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON housekeeping.room (room_category_type_id);
CREATE TABLE IF NOT EXISTS front_desk.guest (
  guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  public_id UUID NOT NULL DEFAULT uuidv7(),
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL,
  species_type_id INTEGER NOT NULL DEFAULT 1,
  phone TEXT,
  country VARCHAR(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_wseermiz PRIMARY KEY (guest_id),
  CONSTRAINT uq_nrhxillz UNIQUE (public_id),
  CONSTRAINT uq_euqhjqyj UNIQUE (email),
  CONSTRAINT fk_tfsdyncw FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_gxlavurt FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON front_desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix_guelbjgz
  ON front_desk.guest USING gin ((front_desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON front_desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON front_desk.guest (loyalty_tier_type_id);
CREATE TABLE IF NOT EXISTS housekeeping.front_desk_note (
  front_desk_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT,
  message TEXT NOT NULL,

  CONSTRAINT pk_tqjhzfev PRIMARY KEY (front_desk_note_id),
  CONSTRAINT fk_nxfxutbe FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_vaarujcd FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_bjarnyne
  ON housekeeping.front_desk_note (dormitory_id, room_id);
CREATE INDEX IF NOT EXISTS ix_mapetmqh
  ON housekeeping.front_desk_note (room_id)
  WHERE room_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS security.door_event (
  door_event_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  scanned_at TIMESTAMPTZ NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT NOT NULL,
  badge_code TEXT NOT NULL,
  species_type_id INTEGER NOT NULL,
  granted BOOLEAN NOT NULL,
  weight_kg DOUBLE PRECISION NOT NULL,
  tariff_eur NUMERIC(10, 2) NOT NULL,
  tags TEXT[] NOT NULL,

  CONSTRAINT pk_ptfkqscu PRIMARY KEY (door_event_id, scanned_at),
  CONSTRAINT fk_hiuktnzy FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE RESTRICT,
  CONSTRAINT fk_ydtfoiww FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE RESTRICT,
  CONSTRAINT fk_orwehxtt FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT
) PARTITION BY RANGE (scanned_at);
CREATE INDEX IF NOT EXISTS ix_vvlsihzt
  ON security.door_event (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_gqpwlohi
  ON security.door_event (room_id);
CREATE INDEX IF NOT EXISTS ix_sjxhenuf
  ON security.door_event (species_type_id);
CREATE TABLE IF NOT EXISTS security.security_shift (
  security_shift_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  shift_code VARCHAR(8) NOT NULL,
  closed_at TIMESTAMPTZ,

  CONSTRAINT pk_vglakzcg PRIMARY KEY (security_shift_id),
  CONSTRAINT uq_mkagmssg UNIQUE (shift_code)
);
CREATE TABLE IF NOT EXISTS security.security_alert (
  logged_by TEXT NOT NULL,
  shift_code VARCHAR(8) NOT NULL,
  security_alert_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  wing VARCHAR(8) NOT NULL,
  dormitory_id BIGINT NOT NULL,
  message TEXT NOT NULL,

  CONSTRAINT pk_oqpbvqbu PRIMARY KEY (security_alert_id, wing),
  CONSTRAINT fk_ukstybnv FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE
) PARTITION BY LIST (wing);
CREATE INDEX IF NOT EXISTS ix_sabviyef
  ON security.security_alert (dormitory_id);
CREATE TABLE IF NOT EXISTS security.keycard_issue (
  logged_by TEXT NOT NULL,
  shift_code VARCHAR(8) NOT NULL,
  keycard_issue_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  badge_code TEXT NOT NULL,

  CONSTRAINT pk_zjmvzeow PRIMARY KEY (keycard_issue_id, guest_id),
  CONSTRAINT fk_nsmnxobo FOREIGN KEY (guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE CASCADE
) PARTITION BY HASH (guest_id);
CREATE INDEX IF NOT EXISTS ix_mscrookt
  ON security.keycard_issue (guest_id);
CREATE TABLE IF NOT EXISTS front_desk.guest_review (
  guest_review_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  score NUMERIC NOT NULL,
  featured BOOLEAN NOT NULL DEFAULT false,
  meta JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_iydhuaso PRIMARY KEY (guest_review_id),
  CONSTRAINT fk_wayqbqtl FOREIGN KEY (guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_csobsljh
  ON front_desk.guest_review (guest_id);
CREATE TABLE IF NOT EXISTS front_desk.guest_review_archive (
  guest_review_archive_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  score NUMERIC NOT NULL,
  archived_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_oitowyfx PRIMARY KEY (guest_review_archive_id),
  CONSTRAINT fk_jcpradxi FOREIGN KEY (guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_prohtqha
  ON front_desk.guest_review_archive (guest_id);
CREATE OR REPLACE FUNCTION security.closed_shift_guard()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM security.security_shift WHERE (security_shift.shift_code = NEW.shift_code) AND (closed_at IS NOT NULL)) THEN
    RAISE EXCEPTION 'cannot log against a closed security shift' USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER tr_closed_shift_guard
  BEFORE INSERT OR UPDATE ON security.security_alert
  FOR EACH ROW
  EXECUTE FUNCTION security.closed_shift_guard();
CREATE OR REPLACE TRIGGER tr_closed_shift_guard
  BEFORE INSERT OR UPDATE ON security.keycard_issue
  FOR EACH ROW
  EXECUTE FUNCTION security.closed_shift_guard();
CREATE OR REPLACE FUNCTION front_desk.forbid_update_delete_guest_review_archive()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'GuestReviewArchive is append-only' USING ERRCODE = 'restrict_violation';
END;
$$;
CREATE OR REPLACE TRIGGER tr_forbid_update_delete
  BEFORE UPDATE OR DELETE ON front_desk.guest_review_archive
  FOR EACH ROW
  EXECUTE FUNCTION front_desk.forbid_update_delete_guest_review_archive();
COMMIT;

-- … 7 more statements in examples/__wire__/arrow_duckdb_lakehouse.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Mapped **ETL**, **ELT**, **EtLT**, and **Reverse ETL** cleanly onto `pgdorm` primitives
> - [x] Loaded typed Polars DataFrames into PostgreSQL via `copy_from_arrow()` (`COPY BINARY`)
> - [x] Extracted PostgreSQL binary `COPY` straight into DuckDB via `__arrow_c_stream__`
> - [x] Archived zero-copy Arrow tables to Parquet and verified them in Polars
> - [x] Executed a **Reverse ETL** write-back directly from a DuckDB SQL relation into PostgreSQL

> [!TIP]
> **🧪 Try it yourself**
>
> Add a second curated row inside `curated_backfill` using `UNION ALL` in DuckDB and re-run the script. Watch `copy_from_arrow` write both Reverse ETL rows back into `door_event_2026_07` in one binary `COPY`.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/arrow/test_arrow.py`](../../tests/integration/arrow/test_arrow.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"LAUNCH DAY! Put a FastAPI booking desk online, add a schema column at peak hour WITHOUT locking out guests, and hand Moby a test suite that catches every regression before it ships!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 16 · The Polar Bears Arrive](16_arrow_polars_analytics.md) | [Chapter 18 · The Booking Desk API →](18_web_api_and_telemetry.md) |
<!-- /dorm:nav -->

# Chapter 15 — A Million Door Scans

<!-- dorm:hero -->
**Act IV · Chapter 15** · 🕛 Month 6 · 00:00 on the 1st · ⏱ 7 min read · 🥜🥜🥜◌◌

`PartitionBy.range()` · `create_partition()` · `default partition` · `partition pruning`

▶ Run it yourself: [`examples/116_partitioning_door_events.py`](../../examples/116_partitioning_door_events.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Month 6, 00:00 on the 1st. Every trunk-activated keycard scanner in Lisbon and Porto logs weight, room number, badge code, and timestamp.*
>
> **👩‍💻 Maya (worried):** One giant `door_event` table grows by a million rows every month. `DELETE FROM door_event WHERE scanned_at < ...` causes massive bloat, and June queries keep dragging through May's data.
>
> **🐼 Panda (smug):** Just keep everything in one table and run a big `DELETE` cron job on Sunday night! Wait… why did autovacuum freeze the lobby?
>
> **🦀 Ferris (happy):** Declarative monthly range partitions. PostgreSQL routes every insert automatically, skips untouched months at query time, and retires old months by dropping one partition in milliseconds.

## The mission

Time-series telemetry like `DoorEvent` begs for PostgreSQL's built-in declarative partitioning. Maya configures it cleanly in Python:

1. declare `DoorEvent` with `pg.PartitionBy.range(cls.scanned_at)` inside `@classmethod def __constraints__(cls)`,
2. attach monthly child partitions (`door_event_2026_05`, `door_event_2026_06`) plus a safety-net `default=True` partition so an unexpected future date never fails an insert,
3. prove with `pool.explain()` that querying June **prunes** May completely and scans only `door_event_2026_06`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Dump every IoT event into one monolithic table forever, then run `DELETE FROM door_event WHERE scanned_at < now() - interval '90 days'`. That dirties gigabytes of heap and index pages, triggers endless `VACUUM` I/O, and still leaves bloated indexes behind.

## 1. Declarative range partitioning with a default catch-all

![Range-partitioned DoorEvent routing May, June and future rows into separate monthly tables so EXPLAIN prunes May](../assets/art/diagrams/partitions.svg)

Look at `DoorEvent` in [`examples/schema.py`](../../examples/schema.py): PostgreSQL requires the partition key (`scanned_at`) to be part of any primary key on a partitioned table, so pgdorm's strict PK check explicitly allows `(door_event_id, scanned_at)`:

<!-- dorm:schema DoorEvent -->
```python title="examples/schema.py · DoorEvent"
class DoorEvent(pg.Table):
    door_event_id: Col[int] = pg.pk(default=pg.identity())
    scanned_at: Col[datetime] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.RESTRICT)
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.RESTRICT)
    badge_code: Col[str]
    species_type_id: Col[Species]
    granted: Col[bool]
    weight_kg: Col[float]
    tariff_eur: Col[Money]
    tags: Col[list[str]] = pg.col(default_factory=list)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.range(cls.scanned_at),)
```
<!-- /dorm:schema -->

Now create the monthly partitions, add a catch-all default partition, and insert events spanning May, June, and August:

<!-- dorm:code partitioning_door_events#setup_partitions_and_events -->
```python title="examples/116_partitioning_door_events.py · setup_partitions_and_events" hl_lines="60"
async def setup_partitions_and_events(
    pool: pg.Pool, dormitory_id: int, room_ids: list[int]
) -> None:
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
    await pool.create_partition(
        DoorEvent,
        name="door_event_default",
        default=True,
    )

    # PostgreSQL routes each row transparently to May, June, or the default partition.
    await pool.execute(
        pg.insert_many(
            DoorEvent,
            [
                DoorEvent(
                    scanned_at=datetime(2026, 5, 18, 21, 0, tzinfo=UTC),
                    dormitory_id=dormitory_id,
                    room_id=room_ids[0],
                    badge_code="MAY-01",
                    species_type_id=Species.PYGMY,
                    granted=True,
                    weight_kg=1850.0,
                    tariff_eur=Decimal("45.00"),
                ),
                DoorEvent(
                    scanned_at=datetime(2026, 6, 12, 8, 30, tzinfo=UTC),
                    dormitory_id=dormitory_id,
                    room_id=room_ids[1],
                    badge_code="JUN-01",
                    species_type_id=Species.MAMMOTH,
                    granted=True,
                    weight_kg=8100.0,
                    tariff_eur=Decimal("250.00"),
                ),
                DoorEvent(
                    scanned_at=datetime(2026, 8, 1, 14, 0, tzinfo=UTC),
                    dormitory_id=dormitory_id,
                    room_id=room_ids[2],
                    badge_code="AUG-DEF",
                    species_type_id=Species.SAVANNA,
                    granted=True,
                    weight_kg=5400.0,
                    tariff_eur=Decimal("120.00"),
                ),
            ],
        )
    )
    (total,) = await pool.one(pg.select(DoorEvent).columns(pg.count()))
    print(f"routed {total} scans across May, June, and default partitions")
    # => routed 3 scans across May, June, and default partitions
```
<!-- /dorm:code -->

**What just happened**

- `pool.create_partition(DoorEvent, name=..., for_values=...)` attaches typed child tables for May and June 2026.
- `pool.create_partition(DoorEvent, name="door_event_default", default=True)` creates a safety net: when the August 1 scan arrives before August's partition exists, PostgreSQL routes it safely into `door_event_default` instead of throwing an error at midnight on the 1st!
- Your application code inserts into and queries **only** `DoorEvent` — partition routing is 100% transparent.

## 2. Prove partition pruning with `EXPLAIN`

Let's query June scans and inspect the live PostgreSQL plan to confirm May is never even touched:

<!-- dorm:code partitioning_door_events#verify_partition_pruning -->
```python title="examples/116_partitioning_door_events.py · verify_partition_pruning" hl_lines="13 20"
async def verify_partition_pruning(pool: pg.Pool) -> None:
    june_q = (
        pg.select(DoorEvent)
        .where(
            (DoorEvent.scanned_at >= datetime(2026, 6, 1, tzinfo=UTC))
            & (DoorEvent.scanned_at < datetime(2026, 7, 1, tzinfo=UTC))
        )
        .order_by(DoorEvent.scanned_at.asc())
        .tag("examples.partition_june_only")
    )
    june_rows = await pool.all(june_q)
    print("June scans:", [(r.badge_code, r.species_type_id.name) for r in june_rows])
    # => June scans: [('JUN-01', 'MAMMOTH')]

    plan = await pool.explain(june_q)
    plan_text = plan.summary()
    pruned_may = "door_event_2026_05" not in plan_text
    hit_june = "door_event_2026_06" in plan_text
    print(f"EXPLAIN pruned May={pruned_may}, scanned June={hit_june}")
    # => EXPLAIN pruned May=True, scanned June=True
```
<!-- /dorm:code -->

**What just happened**

- The half-open timestamp range `[2026-06-01, 2026-07-01)` matches `door_event_2026_06` exactly.
- `pool.explain(june_q)` proves `door_event_2026_05` is pruned out of the execution plan completely (`pruned May=True, scanned June=True`).
- When May ages out next year, retiring a million rows is a single metadata-only `DROP TABLE door_event_2026_05` (or `DETACH PARTITION CONCURRENTLY`) — zero bloat, zero vacuum storm.

> [!TIP]
> **🦀 Ferris' basement: always use half-open `[start, end)` time bounds**
>
> Just like hotel stay dates in [Chapter 6](06_temporal_bookings.md), PostgreSQL range partitions are half-open: `FROM ('2026-06-01') TO ('2026-07-01')` includes `2026-06-01 00:00:00+00` and excludes `2026-07-01 00:00:00+00`. Writing `(scanned_at >= start) & (scanned_at < next_month)` matches the partition boundaries identically and never misses a microsecond at `23:59:59.999999`.

## What PostgreSQL actually received

<!-- dorm:wire partitioning_door_events -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 36 statements in 35 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 2 statements omitted · full transcript in examples/__wire__/partitioning_door_events.sql

-- ── round trip 1 ──
INSERT INTO species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected

-- ── round trip 2 ──
CREATE TABLE IF NOT EXISTS room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_isqnmxfy PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq_wzwrddnw UNIQUE (code)
);

-- ── round trip 3 ──
INSERT INTO room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected

-- ── round trip 4 ──
CREATE TABLE IF NOT EXISTS loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
);

-- ── round trip 5 ──
INSERT INTO loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected

-- ── round trip 6 ──
CREATE TABLE IF NOT EXISTS region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);

-- ── round trip 7 ──
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;

-- ── round trip 8 ──
CREATE TABLE IF NOT EXISTS dormitory (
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
    REFERENCES region (region_id) ON DELETE SET NULL
);

-- ── round trip 9 ──
CREATE INDEX IF NOT EXISTS ix_injmsxfq
  ON dormitory (region_id)
  WHERE region_id IS NOT NULL;

-- ── round trip 10 ──
CREATE TABLE IF NOT EXISTS room (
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
    REFERENCES dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_bychcyoy FOREIGN KEY (room_category_type_id)
    REFERENCES room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500),
  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8)
);

-- ── round trip 11 ──
CREATE INDEX IF NOT EXISTS ix_cgjpzwul
  ON room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;

-- ── round trip 12 ──
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON room (room_category_type_id);

-- ── round trip 13 ──
CREATE TABLE IF NOT EXISTS guest (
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
    REFERENCES species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_gxlavurt FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT
);

-- ── round trip 14 ──
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON guest (last_name, guest_id);

-- ── round trip 15 ──
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON guest (species_type_id);

-- ── round trip 16 ──
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON guest (loyalty_tier_type_id);

-- ── round trip 17 ──
CREATE TABLE IF NOT EXISTS front_desk_note (
  front_desk_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT,
  message TEXT NOT NULL,

  CONSTRAINT pk_tqjhzfev PRIMARY KEY (front_desk_note_id),
  CONSTRAINT fk_nxfxutbe FOREIGN KEY (dormitory_id)
    REFERENCES dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_vaarujcd FOREIGN KEY (room_id)
    REFERENCES room (room_id) ON DELETE SET NULL
);

-- ── round trip 18 ──
CREATE INDEX IF NOT EXISTS ix_bjarnyne
  ON front_desk_note (dormitory_id, room_id);

-- ── round trip 19 ──
CREATE INDEX IF NOT EXISTS ix_mapetmqh
  ON front_desk_note (room_id)
  WHERE room_id IS NOT NULL;

-- ── round trip 20 ──
CREATE TABLE IF NOT EXISTS door_event (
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
    REFERENCES dormitory (dormitory_id) ON DELETE RESTRICT,
  CONSTRAINT fk_ydtfoiww FOREIGN KEY (room_id)
    REFERENCES room (room_id) ON DELETE RESTRICT,
  CONSTRAINT fk_orwehxtt FOREIGN KEY (species_type_id)
    REFERENCES species_type (species_type_id) ON DELETE RESTRICT
) PARTITION BY RANGE (scanned_at);

-- ── round trip 21 ──
CREATE INDEX IF NOT EXISTS ix_vvlsihzt
  ON door_event (dormitory_id);

-- ── round trip 22 ──
CREATE INDEX IF NOT EXISTS ix_gqpwlohi
  ON door_event (room_id);

-- ── round trip 23 ──
CREATE INDEX IF NOT EXISTS ix_sjxhenuf
  ON door_event (species_type_id);

-- ── round trip 24 ──
CREATE TABLE IF NOT EXISTS guest_review (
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
    REFERENCES guest (guest_id) ON DELETE CASCADE
);

-- ── round trip 25 ──
CREATE INDEX IF NOT EXISTS ix_csobsljh
  ON guest_review (guest_id);

-- ── round trip 26 ──
CREATE TABLE IF NOT EXISTS guest_review_archive (
  guest_review_archive_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  score NUMERIC NOT NULL,
  archived_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_oitowyfx PRIMARY KEY (guest_review_archive_id),
  CONSTRAINT fk_jcpradxi FOREIGN KEY (guest_id)
    REFERENCES guest (guest_id) ON DELETE CASCADE
);

-- ── round trip 27 ──
CREATE INDEX IF NOT EXISTS ix_prohtqha
  ON guest_review_archive (guest_id);

-- ── round trip 28 ──
COMMIT;

-- ── round trip 29 · 2 statements pipelined ──
BEGIN;
INSERT INTO dormitory (
  region_id,
  code,
  name,
  city,
  country,
  timezone,
  check_in,
  check_out,
  city_tax,
  opened_on
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING
  dormitory_id,
  region_id,
  code,
  name,
  city,
  country,
  timezone,
  check_in,
  check_out,
  city_tax,
  opened_on;
-- → 1 row

-- ── round trip 30 ──
INSERT INTO room (
  dormitory_id,
  number,
  floor,
  room_category_type_id,
  max_weight_kg,
  max_guests,
  amenities,
  out_of_service
)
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
RETURNING
  room_id,
  dormitory_id,
  number,
  floor,
  room_category_type_id,
  max_weight_kg,
  max_guests,
  amenities,
  out_of_service;
-- → 12 rows

-- ── round trip 31 ──
INSERT INTO guest (
  email,
  first_name,
  last_name,
  species_type_id,
  phone,
  country,
  birth_date,
  loyalty_tier_type_id,
  peanut_points,
  preferences,
  marketing_opt_in
)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord
RETURNING
  guest_id,
  public_id,
  email,
  first_name,
  last_name,
  full_name,
  species_type_id,
  phone,
  country,
  birth_date,
  loyalty_tier_type_id,
  peanut_points,
  preferences,
  marketing_opt_in,
  created_at;
-- → 3 rows

-- ── round trip 32 ──
COMMIT;

-- ── round trip 33 ──
INSERT INTO door_event (
  scanned_at,
  dormitory_id,
  room_id,
  badge_code,
  species_type_id,
  granted,
  weight_kg,
  tariff_eur,
  tags
)
VALUES
  ($1, $2, $3, $4, $5, $6, $7, $8, $9),
  ($10, $11, $12, $13, $14, $15, $16, $17, $18),
  ($19, $20, $21, $22, $23, $24, $25, $26, $27);
-- → 3 affected

-- ── round trip 34 ──
SELECT COUNT(*)
FROM door_event;
-- → 1 row

-- ── round trip 35 ──
SELECT
  door_event_id,
  scanned_at,
  dormitory_id,
  room_id,
  badge_code,
  species_type_id,
  granted,
  weight_kg,
  tariff_eur,
  tags
FROM door_event
WHERE scanned_at >= $1 AND scanned_at < $2
ORDER BY scanned_at ASC
/* op:examples.partition_june_only */;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Declared a range-partitioned table (`PartitionBy.range("scanned_at")`)
> - [x] Created monthly partitions plus a safety-net `default=True` partition
> - [x] Inserted rows transparently into the parent `DoorEvent` table
> - [x] Verified with `pool.explain()` that untouched months are pruned from the query plan

> [!TIP]
> **🧪 Try it yourself**
>
> Add a query for May (`2026-05-01` to `2026-06-01`) in `verify_partition_pruning` and assert that `door_event_2026_06` is pruned while `door_event_2026_05` is scanned.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/models/partitioning/test_partitioning.py`](../../tests/integration/models/partitioning/test_partitioning.py) · [`tests/integration/plans/test_plans.py`](../../tests/integration/plans/test_plans.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"The Polar Bears from the Arctic analytics office just landed. They have a Polars DataFrame of door scans to load AND they want to analyze June's scans in Polars. Do NOT convert rows into Python dicts!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 14 · Lisbon Can't See Porto](14_multitenancy_rls.md) | [Chapter 16 · The Polar Bears Arrive →](16_arrow_polars_analytics.md) |
<!-- /dorm:nav -->

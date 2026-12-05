# Chapter 15 — A Million Door Scans

<!-- dorm:hero -->
**Path 4 · Chapter 15** · 🕛 Month 6 · 00:00 on the 1st · ⏱ 12 min read · 🥜🥜🥜◌◌

`PartitionBy.range()` · `create_partition()` · `default partition` · `partition pruning`

▶ Run it yourself: [`examples/198_partitioning_door_events.py`](../../examples/198_partitioning_door_events.py)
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

Look at `DoorEvent` in [`examples/schema/__init__.py`](../../examples/schema/__init__.py): PostgreSQL requires the partition key (`scanned_at`) to be part of any primary key on a partitioned table, so pgdorm's strict PK check explicitly allows `(door_event_id, scanned_at)`:

<!-- dorm:schema DoorEvent -->
```python title="examples/schema/ · DoorEvent"
class DoorEvent(SecurityTable):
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
```python title="examples/198_partitioning_door_events.py · setup_partitions_and_events" hl_lines="60"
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
```python title="examples/198_partitioning_door_events.py · verify_partition_pruning" hl_lines="13 20"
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

## 3. The night auditor reads the catch-all partition

Scans that fall outside every planned month land in `door_event_default`. That partition is an ordinary relation, so a `read_only=True` model can map it. `create_all` never creates it, and pgdorm refuses any write to it:

<!-- dorm:schema DoorEventDefault -->
```python title="examples/schema/ · DoorEventDefault"
class DoorEventDefault(SecurityTable, read_only=True):
    """The night auditor's read-only view of DoorEvent's catch-all partition (late scans)."""

    door_event_id: Col[int]
    scanned_at: Col[datetime]
    room_id: Col[int]
    badge_code: Col[str]
```
<!-- /dorm:schema -->

<!-- dorm:code partitioning_door_events#night_auditor_reads_the_catch_all -->
```python title="examples/198_partitioning_door_events.py · night_auditor_reads_the_catch_all" hl_lines="10"
async def night_auditor_reads_the_catch_all(pool: pg.Pool) -> None:
    # The catch-all partition is a real table. A read-only model lets the night auditor scan
    # just the scans that fell outside every planned month, without touching May or June.
    late = await pool.all(
        pg.select(DoorEventDefault)
        .columns(DoorEventDefault.badge_code)
        .order_by(DoorEventDefault.scanned_at.asc())
    )
    print("scans outside planned months:", [badge for (badge,) in late])
    # => scans outside planned months: ['AUG-DEF']
```
<!-- /dorm:code -->

## 4. The security desk: LIST and HASH partitions sharing a mixin

Door scans are partitioned by time. The security desk splits its data differently: alerts by **wing** (`LIST`), so the east wing's night shift reads only its own partition, and keycards by **guest** (`HASH`), so a busy herd never piles into one partition. Both tables share the abstract `SecurityDeskLog` mixin, which is never a table of its own:

<!-- dorm:schema SecurityDeskLog, SecurityAlert, KeycardIssue -->
```python title="examples/schema/ · SecurityDeskLog, SecurityAlert, KeycardIssue"
class SecurityDeskLog(SecurityTable, abstract=True):
    """Columns every security-desk table shares (an abstract mixin, never a table itself)."""

    logged_by: Col[str]
    shift_code: Col[Code]

    @classmethod
    def __triggers__(cls) -> tuple[pg.Trigger, ...]:
        return (
            pg.Trigger(
                fn=closed_shift_guard,
                timing=pg.enums.TriggerTiming.BEFORE,
                events=(pg.enums.TriggerEvent.INSERT, pg.enums.TriggerEvent.UPDATE),
                for_each=pg.enums.TriggerLevel.ROW,
            ),
        )


class SecurityAlert(SecurityDeskLog):
    security_alert_id: Col[int] = pg.pk(default=pg.identity())
    wing: Col[Code] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.list(cls.wing),)


class KeycardIssue(SecurityDeskLog):
    keycard_issue_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.pk()
    badge_code: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.PartitionBy.hash(cls.guest_id),
            pg.ForeignKey(
                local_refs=(cls.guest_id,),
                ref_cols=(Guest.guest_id,),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
        )
```
<!-- /dorm:schema -->

<!-- dorm:code partitioning_door_events#security_desk_partitions -->
```python title="examples/198_partitioning_door_events.py · security_desk_partitions" hl_lines="39 58"
async def security_desk_partitions(pool: pg.Pool, dormitory_id: int, guest_ids: list[int]) -> None:
    # Alerts are LIST-partitioned by wing; keycards are HASH-partitioned by guest to spread
    # busy guests. Both share the abstract `SecurityDeskLog` columns (logged_by, shift_code).
    await pool.create_partition(SecurityAlert, name="security_alert_east", for_values="IN ('east')")
    await pool.create_partition(SecurityAlert, name="security_alert_other", default=True)
    for remainder in (0, 1):
        await pool.create_partition(
            KeycardIssue,
            name=f"keycard_issue_{remainder}",
            for_values=f"WITH (MODULUS 2, REMAINDER {remainder})",
        )
    await pool.execute(
        pg.insert_many(
            SecurityAlert,
            [
                SecurityAlert(
                    wing="east",
                    dormitory_id=dormitory_id,
                    message="Trunk stuck in the revolving door",
                    logged_by="Oskar",
                    shift_code="NIGHT",
                ),
                SecurityAlert(
                    wing="west",
                    dormitory_id=dormitory_id,
                    message="Peanut spill on the stairs",
                    logged_by="Maya",
                    shift_code="DAY",
                ),
            ],
        )
    )
    east = await pool.all(
        pg.select(SecurityAlert)
        .columns(SecurityAlert.message, SecurityAlert.logged_by)
        .where(SecurityAlert.wing == "east")
    )
    print("east wing alerts:", east)
    # => east wing alerts: [('Trunk stuck in the revolving door', 'Oskar')]

    await pool.execute(
        pg.insert_many(
            KeycardIssue,
            [
                KeycardIssue(
                    guest_id=guest_id,
                    badge_code=f"KC-{guest_id}",
                    logged_by="Oskar",
                    shift_code="NIGHT",
                )
                for guest_id in guest_ids
            ],
        )
    )
    plan = await pool.explain(pg.select(KeycardIssue).where(KeycardIssue.guest_id == guest_ids[0]))
    scanned = [p for p in ("keycard_issue_0", "keycard_issue_1") if p in plan.summary()]
    print(f"one guest's keycards live in {len(scanned)} of 2 hash partitions")
    # => one guest's keycards live in 1 of 2 hash partitions
```
<!-- /dorm:code -->

**What just happened**

- `PartitionBy.list(cls.wing)` and `PartitionBy.hash(cls.guest_id)` each required their key in the primary key, as PostgreSQL does for partitioned tables.
- The `DEFAULT` partition caught the west-wing alert; `WITH (MODULUS 2, REMAINDER r)` split keycards across two hash partitions.
- Looking up one guest's keycards touched a single hash partition: PostgreSQL pruned the other at plan time.

## What PostgreSQL actually received

<!-- dorm:wire partitioning_door_events -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 68 statements in 19 round trips (captured live on PostgreSQL)</summary>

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

-- … 19 more statements in examples/__wire__/partitioning_door_events.sql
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
| [← Chapter 14 · Lisbon Can't See Porto](14_multitenancy_rls.md) | [Path 5 · Zero-Copy Arrow, Lakehouse & Web APIs →](act4/index.md) |
<!-- /dorm:nav -->

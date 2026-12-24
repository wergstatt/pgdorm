# Chapter 15 — A Million Door Scans

<!-- dorm:hero -->
**Act III · Chapter 15** · 🕛 Month 6 · 00:00 on the 1st · ⏱ 12 min read · 🥜🥜🥜◌◌

`PartitionBy.range()` · `create_partition()` · `default partition` · `partition pruning`

▶ Run it yourself: [`examples/partitioning_door_events.py`](../../examples/partitioning_door_events.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Month 6, 00:00 on the 1st. Every trunk-activated keycard scanner in Lisbon and Porto logs weight, room number, badge code, and timestamp.*
>
> **👩‍💻 Maya (worried):** One giant `door_event` table grows by a million rows every month. `DELETE FROM door_event WHERE scanned_at < ...` causes massive bloat, and June queries keep dragging through May's data.
>
> **🦒 Gerald (smug):** Just keep everything in one table and run a big `DELETE` cron job on Sunday night! Wait… why did autovacuum freeze the lobby?
>
> **🦛 Otis (happy):** Declarative monthly range partitions. PostgreSQL routes every insert automatically, skips untouched months at query time, and retires old months by dropping one partition in milliseconds.

## The mission

Time-series telemetry like `DoorEvent` begs for PostgreSQL's built-in declarative partitioning. Maya configures it cleanly in Python:

1. declare `DoorEvent` with `pgd.PartitionBy.range(cls.scanned_at)` inside `@classmethod def __constraints__(cls)`,
2. attach monthly child partitions (`door_event_2026_05`, `door_event_2026_06`) plus a safety-net `pgd.PartitionBounds.default()` partition so an unexpected future date never fails an insert,
3. prove with `pool.explain()` that querying June **prunes** May completely and scans only `door_event_2026_06`.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Dump every IoT event into one monolithic table forever, then run `DELETE FROM door_event WHERE scanned_at < now() - interval '90 days'`. That dirties gigabytes of heap and index pages, triggers endless `VACUUM` I/O, and still leaves bloated indexes behind.

## 1. Declarative range partitioning with a default catch-all

![Range-partitioned DoorEvent routing May, June and future rows into separate monthly tables so EXPLAIN prunes May](../assets/art/diagrams/partitions.svg)

Look at `DoorEvent` in [`examples/schema/__init__.py`](../../examples/schema/__init__.py): PostgreSQL requires the partition key (`scanned_at`) to be part of any primary key on a partitioned table, so pgdorm's strict PK check explicitly allows `(door_event_id, scanned_at)`:

<!-- dorm:schema DoorEvent -->
```python title="examples/schema/ · DoorEvent"
class DoorEvent(SecurityTable):
    door_event_id: Col[int] = pgd.pk()
    scanned_at: Col[datetime] = pgd.partition_key()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.RESTRICT)
    room_id: Col[int] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.RESTRICT)
    badge_code: Col[str]
    species_type_id: Col[Species]
    granted: Col[bool]
    weight_kg: Col[float]
    tariff_eur: Col[Money]
    tags: Col[list[str]] = pgd.col(default_factory=list)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.PartitionBy.range(cls.scanned_at),)
```
<!-- /dorm:schema -->

Now create the monthly partitions, add a catch-all default partition, and insert events spanning May, June, and August:

<!-- dorm:code partitioning_door_events#setup_partitions_and_events -->
```python title="examples/partitioning_door_events.py · setup_partitions_and_events" hl_lines="80"
async def setup_partitions_and_events(
    pool: pgd.Pool, dormitory_id: int, room_ids: list[int]
) -> None:
    await pool.create_partitions(
        DoorEvent,
        [
            (
                "door_event_2026_05",
                pgd.PartitionBounds.range(
                    datetime(2026, 5, 1, tzinfo=UTC),
                    datetime(2026, 6, 1, tzinfo=UTC),
                ),
            ),
            (
                "door_event_2026_06",
                pgd.PartitionBounds.range(
                    datetime(2026, 6, 1, tzinfo=UTC),
                    datetime(2026, 7, 1, tzinfo=UTC),
                ),
            ),
            ("door_event_default", pgd.PartitionBounds.default()),
        ],
        if_not_exists=True,
    )
    # Re-running with if_not_exists=True is a safe idempotent no-op in 1 RTT.
    await pool.create_partitions(
        DoorEvent,
        [
            (
                "door_event_2026_05",
                pgd.PartitionBounds.range(
                    datetime(2026, 5, 1, tzinfo=UTC),
                    datetime(2026, 6, 1, tzinfo=UTC),
                ),
            ),
        ],
        if_not_exists=True,
    )

    # PostgreSQL routes each row transparently to May, June, or the default partition.
    await pool.execute(
        pgd.insert_many(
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
    (total,) = await pool.one(pgd.select(DoorEvent).columns(pgd.count()))
    print(f"routed {total} scans across May, June, and default partitions")
    # => routed 3 scans across May, June, and default partitions
```
<!-- /dorm:code -->

**What just happened**

- `pool.create_partitions(DoorEvent, [...])` attaches typed child tables for May, June, and the default catch-all partition in **1 RTT**.
- `pool.create_partition(DoorEvent, "door_event_default", pgd.PartitionBounds.default())` creates a safety net: when the August 1 scan arrives before August's partition exists, PostgreSQL routes it safely into `door_event_default` instead of throwing an error at midnight on the 1st!
- Your application code inserts into and queries **only** `DoorEvent` — partition routing is 100% transparent.

## 2. Prove partition pruning with `EXPLAIN`

Let's query June scans and inspect the live PostgreSQL plan to confirm May is never even touched:

<!-- dorm:code partitioning_door_events#verify_partition_pruning -->
```python title="examples/partitioning_door_events.py · verify_partition_pruning" hl_lines="14 24 25 26 27"
async def verify_partition_pruning(pool: pgd.Pool) -> None:
    # Query only June door events so PostgreSQL prunes the May partition at plan time.
    june_q = (
        pgd.select(DoorEvent)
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

    # Inspect EXPLAIN to prove May was pruned and only June was scanned.
    plan = await pool.explain(june_q)
    structure = plan.format_structure()
    assert "door_event_2026_05" not in structure
    assert "door_event_2026_06" in structure
    for line in structure.splitlines():
        if not line.lstrip().startswith(("recheck_cond:", "index_cond:")):
            print(line)
    # => Sort
    # =>   sort_key: [door_event.scanned_at]
    # =>   -> [Outer] Bitmap Heap Scan on door_event_2026_06
    # =>     -> [Outer] Bitmap Index Scan using door_event_2026_06_pkey
```
<!-- /dorm:code -->

**What just happened**

- The half-open timestamp range `[2026-06-01, 2026-07-01)` matches `door_event_2026_06` exactly.
- `pool.explain(june_q).format_structure()` renders the live cost-free execution plan and proves `door_event_2026_05` and `door_event_default` are pruned out completely — only `door_event_2026_06` is scanned.
- When May ages out next year, retiring a million rows is a single metadata-only `DROP TABLE door_event_2026_05` (or `DETACH PARTITION CONCURRENTLY`) — zero bloat, zero vacuum storm.

> [!TIP]
> **🦛 Otis's basement: always use half-open `[start, end)` time bounds**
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
```python title="examples/partitioning_door_events.py · night_auditor_reads_the_catch_all" hl_lines="10"
async def night_auditor_reads_the_catch_all(pool: pgd.Pool) -> None:
    # The catch-all partition is a real table. A read-only model lets the night auditor scan
    # just the scans that fell outside every planned month, without touching May or June.
    late = await pool.all(
        pgd.select(DoorEventDefault)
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


class SecurityAlert(SecurityDeskLog):
    security_alert_id: Col[int] = pgd.pk()
    wing: Col[Code] = pgd.partition_key()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.PartitionBy.list(cls.wing),)


class KeycardIssue(SecurityDeskLog):
    keycard_issue_id: Col[int] = pgd.pk()
    guest_id: Col[int] = pgd.partition_key(Guest, on_delete=pgd.enums.OnDelete.CASCADE)
    badge_code: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.PartitionBy.hash(cls.guest_id),)
```
<!-- /dorm:schema -->

<!-- dorm:code partitioning_door_events#security_desk_partitions -->
```python title="examples/partitioning_door_events.py · security_desk_partitions" hl_lines="45 64"
async def security_desk_partitions(pool: pgd.Pool, dormitory_id: int, guest_ids: list[int]) -> None:
    # Alerts are LIST-partitioned by wing; keycards are HASH-partitioned by guest to spread
    # busy guests. Both share the abstract `SecurityDeskLog` columns (logged_by, shift_code).
    await pool.create_partitions(
        SecurityAlert,
        [
            ("security_alert_east", pgd.PartitionBounds.list("east")),
            ("security_alert_other", pgd.PartitionBounds.default()),
        ],
    )
    await pool.create_partitions(
        KeycardIssue,
        [
            (f"keycard_issue_{remainder}", pgd.PartitionBounds.hash(modulus=2, remainder=remainder))
            for remainder in (0, 1)
        ],
    )
    await pool.execute(
        pgd.insert_many(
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
        pgd.select(SecurityAlert)
        .columns(SecurityAlert.message, SecurityAlert.logged_by)
        .where(SecurityAlert.wing == "east")
    )
    print("east wing alerts:", east)
    # => east wing alerts: [('Trunk stuck in the revolving door', 'Oskar')]

    await pool.execute(
        pgd.insert_many(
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
    plan = await pool.explain(pgd.select(KeycardIssue).where(KeycardIssue.guest_id == guest_ids[0]))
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
<summary>🔭 What PostgreSQL received: 27 statements in 11 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 6 statements pipelined ──
BEGIN;
CREATE TABLE IF NOT EXISTS security.door_event_2026_05 PARTITION OF security.door_event FOR VALUES FROM ('2026-05-01T00:00:00+00:00') TO ('2026-06-01T00:00:00+00:00');
CREATE TABLE IF NOT EXISTS security.door_event_2026_06 PARTITION OF security.door_event FOR VALUES FROM ('2026-06-01T00:00:00+00:00') TO ('2026-07-01T00:00:00+00:00');
CREATE TABLE IF NOT EXISTS security.door_event_default PARTITION OF security.door_event DEFAULT;
SELECT c.relname, pn.nspname, p.relname, pg_catalog.pg_get_expr(c.relpartbound, c.oid), cn.nspname
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS cn ON c.relnamespace = cn.oid
LEFT JOIN pg_catalog.pg_inherits ON pg_inherits.inhrelid = c.oid
LEFT JOIN pg_catalog.pg_class AS p ON pg_inherits.inhparent = p.oid
LEFT JOIN pg_catalog.pg_namespace AS pn ON p.relnamespace = pn.oid
WHERE cn.nspname = $1 AND c.relname = ANY($2);
-- → 3 rows
COMMIT;

-- ── round trip 2 · 4 statements pipelined ──
BEGIN;
CREATE TABLE IF NOT EXISTS security.door_event_2026_05 PARTITION OF security.door_event FOR VALUES FROM ('2026-05-01T00:00:00+00:00') TO ('2026-06-01T00:00:00+00:00');
SELECT c.relname, pn.nspname, p.relname, pg_catalog.pg_get_expr(c.relpartbound, c.oid), cn.nspname
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS cn ON c.relnamespace = cn.oid
LEFT JOIN pg_catalog.pg_inherits ON pg_inherits.inhrelid = c.oid
LEFT JOIN pg_catalog.pg_class AS p ON pg_inherits.inhparent = p.oid
LEFT JOIN pg_catalog.pg_namespace AS pn ON p.relnamespace = pn.oid
WHERE cn.nspname = $1 AND c.relname = ANY($2);
-- → 1 row
COMMIT;

-- ── round trip 3 ──
INSERT INTO security.door_event (scanned_at, dormitory_id, room_id, badge_code, species_type_id, granted, weight_kg, tariff_eur, tags)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9), ($10, $11, $12, $13, $14, $15, $16, $17, $18), ($19, $20, $21, $22, $23, $24, $25, $26, $27);
-- → 3 affected

-- ── round trip 4 ──
SELECT count(*)
FROM security.door_event;
-- → 1 row

-- ── round trip 5 ──
SELECT door_event_id, scanned_at, dormitory_id, room_id, badge_code, species_type_id, granted, weight_kg, tariff_eur, tags
FROM security.door_event
WHERE scanned_at >= $1 AND scanned_at < $2
ORDER BY scanned_at ASC
/* op:examples.partition_june_only */;
-- → 1 row

-- ── round trip 6 ──
SELECT badge_code
FROM security.door_event_default
ORDER BY scanned_at ASC;
-- → 1 row

-- ── round trip 7 · 5 statements pipelined ──
BEGIN;
CREATE TABLE IF NOT EXISTS security.security_alert_east PARTITION OF security.security_alert FOR VALUES IN ('east');
CREATE TABLE IF NOT EXISTS security.security_alert_other PARTITION OF security.security_alert DEFAULT;
SELECT c.relname, pn.nspname, p.relname, pg_catalog.pg_get_expr(c.relpartbound, c.oid), cn.nspname
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS cn ON c.relnamespace = cn.oid
LEFT JOIN pg_catalog.pg_inherits ON pg_inherits.inhrelid = c.oid
LEFT JOIN pg_catalog.pg_class AS p ON pg_inherits.inhparent = p.oid
LEFT JOIN pg_catalog.pg_namespace AS pn ON p.relnamespace = pn.oid
WHERE cn.nspname = $1 AND c.relname = ANY($2);
-- → 2 rows
COMMIT;

-- ── round trip 8 · 5 statements pipelined ──
BEGIN;
CREATE TABLE IF NOT EXISTS security.keycard_issue_0 PARTITION OF security.keycard_issue FOR VALUES WITH (MODULUS 2, REMAINDER 0);
CREATE TABLE IF NOT EXISTS security.keycard_issue_1 PARTITION OF security.keycard_issue FOR VALUES WITH (MODULUS 2, REMAINDER 1);
SELECT c.relname, pn.nspname, p.relname, pg_catalog.pg_get_expr(c.relpartbound, c.oid), cn.nspname
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS cn ON c.relnamespace = cn.oid
LEFT JOIN pg_catalog.pg_inherits ON pg_inherits.inhrelid = c.oid
LEFT JOIN pg_catalog.pg_class AS p ON pg_inherits.inhparent = p.oid
LEFT JOIN pg_catalog.pg_namespace AS pn ON p.relnamespace = pn.oid
WHERE cn.nspname = $1 AND c.relname = ANY($2);
-- → 2 rows
COMMIT;

-- ── round trip 9 ──
INSERT INTO security.security_alert (logged_by, shift_code, wing, dormitory_id, message)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4
FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, ord)
ORDER BY u.ord;
-- → 2 affected

-- ── round trip 10 ──
SELECT message, logged_by
FROM security.security_alert
WHERE wing = $1;
-- → 1 row

-- ── round trip 11 ──
INSERT INTO security.keycard_issue (logged_by, shift_code, guest_id, badge_code)
SELECT u.c0, u.c1, u.c2, u.c3
FROM unnest($1, $2, $3, $4) WITH ORDINALITY AS u(c0, c1, c2, c3, ord)
ORDER BY u.ord;
-- → 3 affected
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Declared a range-partitioned table (`PartitionBy.range(cls.scanned_at)`)
> - [x] Created monthly partitions plus a safety-net `pgd.PartitionBounds.default()` partition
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
> *"Door telemetry is humming! Launch Day is tomorrow morning: wrap the Dormitory in a FastAPI Booking Desk API with `pgd.Create[T]` / `pgd.Patch[T]`, stream JSON straight from Rust via `pool.json()`, and wire up per-query telemetry."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 14 · Lisbon Can't See Porto](14_multitenancy_rls.md) | [Act IV · Web APIs, Telemetry & Online Evolution →](act4/index.md) |
<!-- /dorm:nav -->

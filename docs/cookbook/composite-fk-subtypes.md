# Composite-FK 1:1 Subtype Composition vs. Single-Table Inheritance

**Problem:** Some domain hierarchies fit cleanly inside one table with a typed `pgd.discriminator()` column (Single-Table Inheritance — see [Chapter 7 — Payments & Chores](../story/07_inheritance_payments_tasks.md)). Other hierarchies carry wide, diverging subtype payloads, independent constraints, or separate lifecycle policies where sparse nullable columns bloat one wide table. How do you split subtypes into separate extension tables while guaranteeing **strict 1:1 exclusivity inside PostgreSQL** using declarative constraints and **1-RTT** single-row and bulk writes?

---

## Choosing between STI and composite-FK 1:1 composition

| Pattern | When to pick it | Exclusivity mechanism | Write & read RTTs |
| :--- | :--- | :--- | :--- |
| **Single-Table Inheritance (`pgd.discriminator`)** | Small, cohesive variant sets (2–5 subtypes, few subtype-only columns) queried polymorphically together (`Payment` → `CardPayment` / `VoucherPayment`) | `TypeTable` discriminator + compiler-emitted `CHECK` constraints per variant | 1 RTT insert / 1 RTT polymorphic `SELECT` |
| **Composite-FK 1:1 Extension Composition** | Wide diverging payloads, distinct `NOT NULL` invariants, or subtypes added over time without altering the parent table (`ConciergeEntry` → `IncidentDetail` / `ShuttleDetail`) | Parent `pgd.Unique(entry_id, entry_type_id)` + child `GeneratedMode.STORED` constant + composite `pgd.ForeignKey(..., on_delete=OnDelete.CASCADE)` | 1 RTT single-row (`tx.pipeline` + `pgd.fn.currval`), 1 RTT bulk (`MERGE ... ON FALSE` CTE), 1 RTT nested `.into(...)` |

> [!TIP]
> **Why `GeneratedMode.STORED` instead of `VIRTUAL`?**
>
> PostgreSQL does not allow `FOREIGN KEY`, `UNIQUE`, or `INDEX` definitions to reference a `VIRTUAL` generated column. `pgdorm` fails fast with `SchemaLintError` at model definition time and steers you to `pgd.generated(mode=pgd.enums.GeneratedMode.STORED)` for the constant subtype tag column.

---

## 1. Single-row 1-RTT insert (`tx.pipeline(commit=True)` + `pgd.fn.currval`)

Insert the parent `ConciergeEntry` and its 1:1 `IncidentDetail` extension inside one single-`Sync` pipeline. `pgd.fn.currval(ConciergeEntry.concierge_entry_id)` chains the newly generated identity key directly on the PostgreSQL server — zero extra round trips:

<!-- dorm:code cookbook_composite_fk_subtypes#insert_single_subtype_1rtt -->
```python title="examples/cookbook_composite_fk_subtypes.py · insert_single_subtype_1rtt" hl_lines="28"
async def insert_single_subtype_1rtt(pool: pgd.Pool, dorm: Dormitory) -> ConciergeEntry:
    # Insert a parent entry and its 1:1 IncidentDetail in 1 RTT using tx.pipeline + currval.
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_entry = pipe.add(
            pgd.insert(ConciergeEntry)
            .values(
                ConciergeEntry(
                    dormitory_id=dorm.dormitory_id,
                    concierge_entry_type_id=ConciergeEntryType.INCIDENT,
                    summary="Loose brass valve in mud spa",
                )
            )
            .returning(ConciergeEntry)
        )
        h_detail = pipe.add(
            pgd.insert(IncidentDetail)
            .values(
                concierge_entry_id=pgd.fn.currval(ConciergeEntry.concierge_entry_id),
                severity=2,
                notes="Maintenance notified before morning rush",
            )
            .returning(IncidentDetail)
        )
    assert tr.rtts == 1
    entry = h_entry.one()
    detail = h_detail.one()
    print(f"single-row insert ({tr.rtts} RTT): {entry.summary} [severity={detail.severity}]")
    # => single-row insert (1 RTT): Loose brass valve in mud spa [severity=2]
    return entry
```
<!-- /dorm:code -->

---

## 2. Bulk *N*-row 1-RTT insert (`MERGE ... USING input ON FALSE` writable CTE)

`INSERT ... RETURNING` cannot return columns from its source input — which traditionally forced bulk parent+child inserts into either 2 RTTs or fragile positional `WITH ORDINALITY` zipping. In PostgreSQL, `MERGE ... USING <cte> ON FALSE WHEN NOT MATCHED THEN INSERT ... RETURNING t.id, s.payload` returns **both** the server-generated parent key and the correlated child payload columns in one deterministic writable CTE:

<!-- dorm:code cookbook_composite_fk_subtypes#bulk_insert_subtypes_1rtt -->
```python title="examples/cookbook_composite_fk_subtypes.py · bulk_insert_subtypes_1rtt" hl_lines="55"
async def bulk_insert_subtypes_1rtt(pool: pgd.Pool, dorm: Dormitory) -> list[ShuttleDetail]:
    # Bulk-insert N parent entries + N ShuttleDetail rows in 1 RTT via MERGE ... ON FALSE CTE.
    batch = [
        ("Airport pickup — Jumbo", "TRUNK-01", "Gate A"),
        ("Station transfer — Pip", "TRUNK-02", "Gate C"),
        ("Harbor tour — Barnaby", "TRUNK-03", "Pier 4"),
    ]
    u = pgd.unnest(
        dormitory_id=[dorm.dormitory_id] * len(batch),
        concierge_entry_type_id=[int(ConciergeEntryType.SHUTTLE)] * len(batch),
        summary=[r[0] for r in batch],
        vehicle_code=[r[1] for r in batch],
        pickup_gate=[r[2] for r in batch],
    )
    inp = pgd.cte("input", pgd.select(u))
    ins_parent = pgd.cte(
        "ins_parent",
        pgd.merge(ConciergeEntry)
        .using(inp)
        .on_never()
        .when_not_matched_insert(
            dormitory_id=inp[ConciergeEntry.dormitory_id],
            concierge_entry_type_id=inp[ConciergeEntry.concierge_entry_type_id],
            summary=inp[ConciergeEntry.summary],
        )
        .returning(
            ConciergeEntry.concierge_entry_id,
            inp[ShuttleDetail.vehicle_code],
            inp[ShuttleDetail.pickup_gate],
        ),
    )
    bulk_stmt = pgd.with_(
        inp,
        ins_parent,
        query=pgd.insert(ShuttleDetail)
        .from_select(
            pgd.select(ins_parent).columns(
                ins_parent[ConciergeEntry.concierge_entry_id],
                ins_parent[ShuttleDetail.vehicle_code],
                ins_parent[ShuttleDetail.pickup_gate],
            ),
            columns=[
                ShuttleDetail.concierge_entry_id,
                ShuttleDetail.vehicle_code,
                ShuttleDetail.pickup_gate,
            ],
        )
        .returning(ShuttleDetail),
    )
    async with pool.trace() as tr:
        shuttles = await pool.all(bulk_stmt)
    assert tr.rtts == 1
    codes = sorted(s.vehicle_code for s in shuttles)
    print(f"bulk-insert ({tr.rtts} RTT): {len(shuttles)} shuttles {codes}")
    # => bulk-insert (1 RTT): 3 shuttles ['TRUNK-01', 'TRUNK-02', 'TRUNK-03']
    return shuttles
```
<!-- /dorm:code -->

---

## 3. 1-RTT nested `.into(...)` hydration across extension tables

Because each subtype declares an unambiguous composite FK referencing `(concierge_entry_id, concierge_entry_type_id)` backed by its composite `UNIQUE` index, `.left_join(IncidentDetail).left_join(ShuttleDetail).into(EntryView)` auto-resolves both joins and hydrates each slotted table slice directly via pre-bound slot setters in **1 RTT**:

<!-- dorm:code cookbook_composite_fk_subtypes#hydrate_composed_entries_1rtt -->
```python title="examples/cookbook_composite_fk_subtypes.py · hydrate_composed_entries_1rtt" hl_lines="14 18 24 25 26"
async def hydrate_composed_entries_1rtt(pool: pgd.Pool) -> None:
    # Hydrate ConciergeEntry plus optional IncidentDetail and ShuttleDetail slices in 1 RTT.
    q = (
        pgd.select(ConciergeEntry)
        .left_join(IncidentDetail)
        .left_join(ShuttleDetail)
        .order_by(ConciergeEntry.concierge_entry_id.asc())
        .into(EntryView)
    )
    async with pool.trace() as tr:
        views = await pool.all(q)
    assert tr.rtts == 1
    print(f"hydrated {len(views)} composed entries ({tr.rtts} RTT):")
    # => hydrated 4 composed entries (1 RTT):
    for view in views:
        if view.incident is not None:
            print(f"  INCIDENT: {view.entry.summary} -> sev={view.incident.severity}")
            # =>   INCIDENT: Loose brass valve in mud spa -> sev=2
        elif view.shuttle is not None:
            print(
                f"  SHUTTLE: {view.entry.summary} -> "
                f"{view.shuttle.vehicle_code} @ {view.shuttle.pickup_gate}"
            )
            # =>   SHUTTLE: Airport pickup — Jumbo -> TRUNK-01 @ Gate A
            # =>   SHUTTLE: Station transfer — Pip -> TRUNK-02 @ Gate C
            # =>   SHUTTLE: Harbor tour — Barnaby -> TRUNK-03 @ Pier 4
```
<!-- /dorm:code -->

---

## 4. Database-enforced subtype exclusivity (zero triggers)

Every integrity rule is enforced natively by PostgreSQL's foreign-key and unique constraints — regardless of which client or migration writes to the table:

<!-- dorm:code cookbook_composite_fk_subtypes#verify_db_enforced_exclusivity -->
```python title="examples/cookbook_composite_fk_subtypes.py · verify_db_enforced_exclusivity" hl_lines="17 27 41 50"
async def verify_db_enforced_exclusivity(
    pool: pgd.Pool, incident_entry: ConciergeEntry, shuttle: ShuttleDetail
) -> None:
    # Prove PostgreSQL rejects wrong subtypes, parent type mutations, duplicates, and cascades.
    try:
        await pool.execute(
            pgd.insert(IncidentDetail).values(
                IncidentDetail(
                    concierge_entry_id=shuttle.concierge_entry_id,
                    severity=5,
                    notes="Wrong subtype table",
                )
            )
        )
    except pgd.errors.ForeignKeyViolationError:
        print("wrong subtype blocked by composite FK: ForeignKeyViolationError")
        # => wrong subtype blocked by composite FK: ForeignKeyViolationError

    try:
        await pool.execute(
            pgd.update(ConciergeEntry)
            .set(concierge_entry_type_id=ConciergeEntryType.SHUTTLE)
            .where(ConciergeEntry.concierge_entry_id == incident_entry.concierge_entry_id)
        )
    except pgd.errors.ForeignKeyViolationError:
        print("parent type mutation blocked by composite FK: ForeignKeyViolationError")
        # => parent type mutation blocked by composite FK: ForeignKeyViolationError

    try:
        await pool.execute(
            pgd.insert(IncidentDetail).values(
                IncidentDetail(
                    concierge_entry_id=incident_entry.concierge_entry_id,
                    severity=1,
                    notes="Duplicate 1:1 child",
                )
            )
        )
    except pgd.errors.UniqueViolationError:
        print("duplicate 1:1 extension blocked by composite UNIQUE: UniqueViolationError")
        # => duplicate 1:1 extension blocked by composite UNIQUE: UniqueViolationError

    await pool.execute(
        pgd.delete(ConciergeEntry).where(
            ConciergeEntry.concierge_entry_id == incident_entry.concierge_entry_id
        )
    )
    remaining = await pool.scalar(pgd.select(IncidentDetail).columns(pgd.fn.count()))
    print(f"after parent delete (ON DELETE CASCADE): remaining incidents={remaining}")
    # => after parent delete (ON DELETE CASCADE): remaining incidents=0
```
<!-- /dorm:code -->

---

## Live wire transcript

<!-- dorm:wire cookbook_composite_fk_subtypes -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 11 statements in 8 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 4 statements pipelined ──
BEGIN;
INSERT INTO desk.concierge_entry (dormitory_id, concierge_entry_type_id, summary)
VALUES ($1, $2, $3)
RETURNING concierge_entry_id, dormitory_id, concierge_entry_type_id, summary;
-- → 1 row
INSERT INTO desk.incident_detail (concierge_entry_id, severity, notes)
VALUES (currval(pg_get_serial_sequence('desk.concierge_entry', 'concierge_entry_id')), $1, $2)
RETURNING incident_detail_id, concierge_entry_id, concierge_entry_type_id, severity, notes;
-- → 1 row
COMMIT;

-- ── round trip 2 ──
WITH input AS (
  SELECT u.dormitory_id, u.concierge_entry_type_id, u.summary, u.vehicle_code, u.pickup_gate, u.ord
  FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(dormitory_id, concierge_entry_type_id, summary, vehicle_code, pickup_gate, ord)
),
ins_parent AS (
  MERGE INTO desk.concierge_entry AS t
  USING input AS s
  ON FALSE
  WHEN NOT MATCHED THEN
    INSERT (dormitory_id, concierge_entry_type_id, summary)
    VALUES (s.dormitory_id, s.concierge_entry_type_id, s.summary)
  RETURNING t.concierge_entry_id, s.vehicle_code, s.pickup_gate
)
INSERT INTO desk.shuttle_detail (concierge_entry_id, vehicle_code, pickup_gate)
SELECT concierge_entry_id, vehicle_code, pickup_gate
FROM ins_parent
RETURNING shuttle_detail_id, concierge_entry_id, concierge_entry_type_id, vehicle_code, pickup_gate;
-- → 3 rows

-- ── round trip 3 ──
SELECT concierge_entry.concierge_entry_id, concierge_entry.dormitory_id, concierge_entry.concierge_entry_type_id, concierge_entry.summary, incident_detail.incident_detail_id, incident_detail.concierge_entry_id, incident_detail.concierge_entry_type_id, incident_detail.severity, incident_detail.notes, shuttle_detail.shuttle_detail_id, shuttle_detail.concierge_entry_id, shuttle_detail.concierge_entry_type_id, shuttle_detail.vehicle_code, shuttle_detail.pickup_gate
FROM desk.concierge_entry
LEFT JOIN desk.incident_detail USING (concierge_entry_id, concierge_entry_type_id)
LEFT JOIN desk.shuttle_detail USING (concierge_entry_id, concierge_entry_type_id)
ORDER BY concierge_entry.concierge_entry_id ASC;
-- → 4 rows

-- ── round trip 4 ──
INSERT INTO desk.incident_detail (concierge_entry_id, severity, notes)
VALUES ($1, $2, $3);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23503

-- ── round trip 5 ──
UPDATE desk.concierge_entry
SET concierge_entry_type_id = $1
WHERE concierge_entry_id = $2;
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23503

-- ── round trip 6 ──
INSERT INTO desk.incident_detail (concierge_entry_id, severity, notes)
VALUES ($1, $2, $3);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23505

-- ── round trip 7 ──
DELETE FROM desk.concierge_entry
WHERE concierge_entry_id = $1;
-- → 1 affected

-- ── round trip 8 ──
SELECT count(*)
FROM desk.incident_detail;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← FastAPI Nested Endpoints](fastapi_nested_endpoints.md) | [Graph Topology & Shortest Paths →](graph-topology-and-paths.md) |
<!-- /dorm:nav -->

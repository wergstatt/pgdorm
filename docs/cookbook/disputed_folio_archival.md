# Disputed Folio Archival & Audit Trail

**Problem:** A guest disputes a folio charge or review. You need to triage low-scoring records without hauling heavy JSONB or text blobs over the wire, move disputed entries into an immutable audit archive atomically, prove that nobody can tamper with the archive afterwards, and keep live booking and revenue rollups intact without breaking foreign keys.

---

## Architecture at a glance

- **`Select.select_except(...)`** drops heavy columns (`body`, `meta`, `featured`, `created_at`) during triage while keeping all remaining columns typed.
- **`pg.insert(GuestReviewArchive).from_select(...).returning(...)`** copies matching rows directly inside PostgreSQL in one statement and returns the newly assigned archive IDs.
- **Append-only `Trigger`** (`pg.triggers.forbid` on `GuestReviewArchive`) rejects any `UPDATE` or `DELETE` inside PostgreSQL with SQLSTATE `23001`.
- **`View` & `MaterializedView`** (`DormitoryHeadcount` and `DormitoryRevenue`) verify that the guest's booking and payment totals stay consistent across the archival transaction.

---

## 1. Seed the disputed folio

<!-- dorm:code cookbook_disputed_folio_archival#seed_disputed_folio -->
```python title="examples/cookbook_disputed_folio_archival.py · seed_disputed_folio"
async def seed_disputed_folio(pool: pg.Pool) -> tuple[Dormitory, Guest, Booking]:
    # Provision archival tables, views, triggers, and seed a guest with one disputed review.
    await pool.create_all(*ARCHIVAL_TABLES)
    assert issubclass(DormitoryHeadcount, pg.View)
    assert issubclass(DormitoryRevenue, pg.MaterializedView)
    assert all(isinstance(t, pg.Trigger) for t in GuestReviewArchive.__triggers__())

    dorm = await pool.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="The Elephant Dormitory — Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory)
    )
    guest = await pool.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="dumbo@savanna.org",
                first_name="Dumbo",
                last_name="Zambezi",
                species_type_id=Species.SAVANNA,
                country="ZW",
            )
        )
        .returning(Guest)
    )
    booking = await pool.one(
        pg.insert(Booking)
        .values(
            Booking(
                reference_code="LIS-DISP-001",
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pg.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 4)),
            )
        )
        .returning(Booking)
    )
    await pool.execute(
        pg.insert(CardPayment).values(
            CardPayment(
                booking_id=booking.booking_id,
                amount=Decimal("240.00"),
                paid_at=datetime(2026, 8, 1, 14, 0, tzinfo=UTC),
                card_last4="4242",
            )
        )
    )
    await pool.execute(
        pg.insert_many(
            GuestReview,
            [
                GuestReview(
                    guest_id=guest.guest_id,
                    title="Disputed minibar peanut charge",
                    body="Charged twice for evening roasted peanuts.",
                    score=Decimal("1.5"),
                ),
                GuestReview(
                    guest_id=guest.guest_id,
                    title="Spacious savanna bunk",
                    body="Comfortable mattress and quiet hallway.",
                    score=Decimal("4.8"),
                ),
            ],
        )
    )
    return dorm, guest, booking
```
<!-- /dorm:code -->

---

## 2. Triage, archive atomically, and verify audit & rollups

<!-- dorm:code cookbook_disputed_folio_archival#archive_disputed_reviews -->
```python title="examples/cookbook_disputed_folio_archival.py · archive_disputed_reviews" hl_lines="12 39 50 69"
async def archive_disputed_reviews(pool: pg.Pool, dorm: Dormitory, booking: Booking) -> None:
    # 1. Inspect reviews with select_except() to drop heavy JSONB/body columns from triage.
    triage_rows = await pool.all(
        pg.select(GuestReview)
        .select_except(
            GuestReview.body, GuestReview.meta, GuestReview.featured, GuestReview.created_at
        )
        .where(GuestReview.score < Decimal("3.0"))
        .order_by(GuestReview.guest_review_id.asc())
    )
    print(f"triage disputed count={len(triage_rows)} title={triage_rows[0][2]!r}")
    # => triage disputed count=1 title='Disputed minibar peanut charge'

    # 2. Copy disputed reviews into the append-only archive with INSERT ... SELECT RETURNING.
    async with pool.transaction() as tx:
        disputed_src = (
            pg.select(GuestReview)
            .columns(GuestReview.guest_id, GuestReview.title, GuestReview.score)
            .where(GuestReview.score < Decimal("3.0"))
        )
        archived = await tx.all(
            pg.insert(GuestReviewArchive)
            .from_select(
                disputed_src,
                columns=(
                    GuestReviewArchive.guest_id,
                    GuestReviewArchive.title,
                    GuestReviewArchive.score,
                ),
            )
            .returning(
                GuestReviewArchive.guest_review_archive_id,
                GuestReviewArchive.title,
                GuestReviewArchive.score,
            )
        )
        await tx.execute(pg.delete(GuestReview).where(GuestReview.score < Decimal("3.0")))
    print(f"archived={len(archived)} title={archived[0][1]!r} score={archived[0][2]}")
    # => archived=1 title='Disputed minibar peanut charge' score=1.5

    # 3. Append-only Trigger blocks tampering with archived audit records (SQLSTATE 23001).
    try:
        await pool.execute(
            pg.delete(GuestReviewArchive).where(
                GuestReviewArchive.guest_review_archive_id == archived[0][0]
            )
        )
    except pg.PostgresError as exc:
        print(f"archive trigger blocked delete: {exc.sqlstate}")
        # => archive trigger blocked delete: 23001

    # 4. Live View + CONCURRENTLY-refreshed MaterializedView confirm folio & FK integrity.
    await pool.refresh(DormitoryRevenue, concurrently=True)
    async with pool.pipeline() as pipe:
        h_headcount = pipe.add(
            pg.select(DormitoryHeadcount).where(
                DormitoryHeadcount.dormitory_id == dorm.dormitory_id
            )
        )
        h_rev = pipe.add(
            pg.select(DormitoryRevenue).where(DormitoryRevenue.dormitory_id == dorm.dormitory_id)
        )
    headcount = h_headcount.one()
    rev = h_rev.one()
    print(
        f"folio intact ref={booking.reference_code} "
        f"bookings={headcount.booking_count} revenue={rev.total_revenue}"
    )
    # => folio intact ref=LIS-DISP-001 bookings=1 revenue=240.00
```
<!-- /dorm:code -->

**Key takeaways**

- Because `GuestReviewArchive` references `Guest` via `guest_id` and `Booking` / `Payment` remain untouched, referential integrity holds throughout the archival workflow.
- Refreshing `DormitoryRevenue` with `await pool.refresh(DormitoryRevenue, concurrently=True)` updates the materialized rollup without blocking concurrent readers.

---

## Live wire transcript

<!-- dorm:wire cookbook_disputed_folio_archival -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 9 statements in 7 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT guest_review_id, guest_id, title, score
FROM desk.guest_review
WHERE score < $1
ORDER BY guest_review_id ASC;
-- → 1 row

-- ── round trip 2 · 2 statements pipelined ──
BEGIN;
INSERT INTO desk.guest_review_archive (guest_id, title, score)
SELECT guest_id, title, score
FROM desk.guest_review
WHERE score < $1
RETURNING guest_review_archive_id, title, score;
-- → 1 row

-- ── round trip 3 ──
DELETE FROM desk.guest_review
WHERE score < $1;
-- → 1 affected

-- ── round trip 4 ──
COMMIT;

-- ── round trip 5 ──
DELETE FROM desk.guest_review_archive
WHERE guest_review_archive_id = $1;
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23001

-- ── round trip 6 ──
REFRESH MATERIALIZED VIEW CONCURRENTLY desk.dormitory_revenue;

-- ── round trip 7 · 2 statements pipelined ──
SELECT dormitory_id, booking_count
FROM desk.dormitory_headcount
WHERE dormitory_id = $1;
-- → 1 row
SELECT dormitory_id, payment_count, total_revenue
FROM desk.dormitory_revenue
WHERE dormitory_id = $1;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Cookbook](index.md) | [Rolling Blue/Green Deploy →](rolling_blue_green_deploy.md) |
<!-- /dorm:nav -->

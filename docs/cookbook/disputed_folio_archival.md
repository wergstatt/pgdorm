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
```python title="examples/cookbook_disputed_folio_archival.py · archive_disputed_reviews" hl_lines="12 39 50 64"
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
    headcount = await pool.one(
        pg.select(DormitoryHeadcount).where(DormitoryHeadcount.dormitory_id == dorm.dormitory_id)
    )
    rev = await pool.one(
        pg.select(DormitoryRevenue).where(DormitoryRevenue.dormitory_id == dorm.dormitory_id)
    )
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
<summary>🔭 What PostgreSQL received: 70 statements in 14 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 56 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS desk;
CREATE OR REPLACE FUNCTION desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
COMMENT ON FUNCTION desk.immutable_unaccent(TEXT) IS 'unaccent dictionary is pinned to public.unaccent';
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
CREATE TABLE IF NOT EXISTS ops.room (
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
  ON ops.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON ops.room (room_category_type_id);
CREATE TABLE IF NOT EXISTS desk.guest (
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
  ON desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix_rgcvnxex
  ON desk.guest USING gin ((desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON desk.guest (loyalty_tier_type_id);
CREATE TABLE IF NOT EXISTS core.booking_status_type (
  booking_status_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_tvoondlt PRIMARY KEY (booking_status_type_id),
  CONSTRAINT uq_dqtlqyuy UNIQUE (code)
);
INSERT INTO core.booking_status_type (booking_status_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10)
ON CONFLICT (booking_status_type_id) DO NOTHING;
-- → 5 affected
CREATE TABLE IF NOT EXISTS core.booking_channel_type (
  booking_channel_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_syomxykx PRIMARY KEY (booking_channel_type_id),
  CONSTRAINT uq_ejhlwkrw UNIQUE (code)
);
INSERT INTO core.booking_channel_type (booking_channel_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (booking_channel_type_id) DO NOTHING;
-- → 3 affected
CREATE TABLE IF NOT EXISTS core.payment_method_type (
  payment_method_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_glwwving PRIMARY KEY (payment_method_type_id),
  CONSTRAINT uq_wvevhspk UNIQUE (code)
);
INSERT INTO core.payment_method_type (payment_method_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (payment_method_type_id) DO NOTHING;
-- → 3 affected
CREATE TABLE IF NOT EXISTS desk.booking (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_pqoixbdn PRIMARY KEY (booking_id),
  CONSTRAINT uq_jdwdrdoy UNIQUE (reference_code),
  CONSTRAINT fk_kmdrxfhm FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_txdzmfwe FOREIGN KEY (primary_guest_id)
    REFERENCES desk.guest (guest_id) ON DELETE RESTRICT,
  CONSTRAINT fk_ehvcwbxj FOREIGN KEY (booking_status_type_id)
    REFERENCES core.booking_status_type (booking_status_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_yvntgxmo FOREIGN KEY (booking_channel_type_id)
    REFERENCES core.booking_channel_type (booking_channel_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ypybwupj
  ON desk.booking (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_anoydxhl
  ON desk.booking (primary_guest_id);
CREATE INDEX IF NOT EXISTS ix_mlojkudg
  ON desk.booking (booking_status_type_id);
CREATE INDEX IF NOT EXISTS ix_tzapozhe
  ON desk.booking (booking_channel_type_id);
CREATE TABLE IF NOT EXISTS desk.payment (
  payment_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  payment_method_type_id INTEGER NOT NULL,
  booking_id BIGINT NOT NULL,
  amount NUMERIC(10, 2) NOT NULL,
  paid_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  card_last4 TEXT,
  iban TEXT,
  voucher_code TEXT,

  CONSTRAINT pk_xhzdjgew PRIMARY KEY (payment_id),
  CONSTRAINT fk_ecitomuj FOREIGN KEY (payment_method_type_id)
    REFERENCES core.payment_method_type (payment_method_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_glkhjuul FOREIGN KEY (booking_id)
    REFERENCES desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT ck_yyagstqt CHECK ("payment_method_type_id" <> 1 OR ("card_last4" IS NOT NULL AND "iban" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck_ryntgacf CHECK ("payment_method_type_id" <> 2 OR ("iban" IS NOT NULL AND "card_last4" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck_lzbeeoik CHECK ("payment_method_type_id" <> 3 OR ("voucher_code" IS NOT NULL AND "card_last4" IS NULL AND "iban" IS NULL)),
  CONSTRAINT ck_atygaxke CHECK ("payment_method_type_id" IN (1, 2, 3))
);
CREATE INDEX IF NOT EXISTS ix_wiytzcyc
  ON desk.payment (payment_method_type_id);
CREATE INDEX IF NOT EXISTS ix_jxncxkqt
  ON desk.payment (booking_id);
CREATE TABLE IF NOT EXISTS desk.guest_review (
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
    REFERENCES desk.guest (guest_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_csobsljh
  ON desk.guest_review (guest_id);
CREATE TABLE IF NOT EXISTS desk.guest_review_archive (
  guest_review_archive_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  score NUMERIC NOT NULL,
  archived_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_oitowyfx PRIMARY KEY (guest_review_archive_id),
  CONSTRAINT fk_jcpradxi FOREIGN KEY (guest_id)
    REFERENCES desk.guest (guest_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_prohtqha
  ON desk.guest_review_archive (guest_id);
CREATE OR REPLACE VIEW desk.dormitory_headcount AS
SELECT dormitory_id, count(booking_id) AS booking_count
FROM desk.booking
GROUP BY dormitory_id;
COMMENT ON VIEW desk.dormitory_headcount IS 'Active booking headcount per dormitory.';
CREATE MATERIALIZED VIEW desk.dormitory_revenue AS
SELECT booking.dormitory_id, count(payment.payment_id) AS payment_count, sum(payment.amount) AS total_revenue
FROM desk.booking
JOIN desk.payment USING (booking_id)
GROUP BY booking.dormitory_id
WITH DATA;
CREATE UNIQUE INDEX IF NOT EXISTS ix_ezptwghz
  ON desk.dormitory_revenue (dormitory_id);
COMMENT ON MATERIALIZED VIEW desk.dormitory_revenue IS 'Materialized payment revenue rollup per dormitory.';
CREATE OR REPLACE FUNCTION desk.immutable_reference_code_created_at_booking()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.reference_code IS DISTINCT FROM OLD.reference_code THEN
    RAISE EXCEPTION 'column ''reference_code'' is immutable' USING ERRCODE = 'restrict_violation';
  END IF;
  IF NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'column ''created_at'' is immutable' USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER tr_immutable_reference_code_created_at
  BEFORE UPDATE ON desk.booking
  FOR EACH ROW
  EXECUTE FUNCTION desk.immutable_reference_code_created_at_booking();
CREATE OR REPLACE FUNCTION desk.stamp_updated_at_booking()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER tr_stamp_updated_at
  BEFORE INSERT OR UPDATE ON desk.booking
  FOR EACH ROW
  EXECUTE FUNCTION desk.stamp_updated_at_booking();
CREATE OR REPLACE FUNCTION desk.forbid_update_delete_guest_review_archive()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'GuestReviewArchive is append-only' USING ERRCODE = 'restrict_violation';
END;
$$;
CREATE OR REPLACE TRIGGER tr_forbid_update_delete
  BEFORE UPDATE OR DELETE ON desk.guest_review_archive
  FOR EACH ROW
  EXECUTE FUNCTION desk.forbid_update_delete_guest_review_archive();
COMMIT;

-- … 14 more statements in examples/__wire__/cookbook_disputed_folio_archival.sql
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Cookbook](index.md) | [Rolling Blue/Green Deploy →](rolling_blue_green_deploy.md) |
<!-- /dorm:nav -->

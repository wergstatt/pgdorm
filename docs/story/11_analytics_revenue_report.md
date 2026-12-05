# Chapter 11 — The Morning Revenue Digest

<!-- dorm:hero -->
**Path 4 · Chapter 11** · 🕛 Month 2 · 06:00 · ⏱ 9 min read · 🥜🥜🥜◌◌

`FILTER (WHERE …)` · `ROLLUP` · `grouping()` · `window frames` · `qualify()`

▶ Run it yourself: [`examples/173_analytics_revenue_report.py`](../../examples/173_analytics_revenue_report.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *Month 2, 06:00. Coffee is brewing. Porto's first bookings are in, and Management wants a multi-city revenue digest on their desk.*
>
> **📝 Management:** "City subtotals, peanut-bar revenue, grand total, AND the single largest charge in every city. By 06:15."
>
> **🐼 Panda (smug):** Fetch every `Charge` row into Python, loop over them with a `defaultdict`, sort each city list in memory, slice `[:1]`, and sum everything again for the grand total!
>
> **👩‍💻 Maya (smug):** Or ask PostgreSQL. It has `ROLLUP`, `FILTER`, window functions, and `QUALIFY` — and ships back five finished summary rows instead of five million charges.

## The mission

Pulling raw financial ledgers across the wire just to group, sum, and rank them in Python wastes bandwidth, RAM, and CPU. Maya builds Management's entire morning digest inside PostgreSQL using typed ORM analytics primitives:

1. **Multi-city subtotals + grand total + conditional sum** in one query via `pg.rollup()`, `pg.grouping()`, and `.filter(...)` (`FILTER (WHERE ...)`),
2. **Top-1 charge per city + running total + ticket bucket** via `pg.row_number().over(...)`, `pg.rows_between(...)`, `pg.case(...)`, and `.qualify(...)`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> `charges = await pool.all(pg.select(Charge))` followed by 60 lines of nested Python `for`-loops, `itertools.groupby`, and `Decimal` accumulators. Works fine with 4 charges in dev; OOM-kills the web worker six months later when the ledger hits 4 million rows.

## 1. Seed two cities (Lisbon and Porto)

First, our example adds Porto alongside Lisbon with a mix of room nights, peanut bar tabs, and a Douro river mud bath:

<!-- dorm:code analytics_revenue_report#seed_multi_city_folios -->
```python title="examples/173_analytics_revenue_report.py · seed_multi_city_folios"
async def seed_multi_city_folios(pool: pg.Pool, lisbon: Dormitory, guests: list[Guest]) -> None:
    porto = await pool.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="OPO",
                name="The Elephant Dormitory — Porto",
                city="Porto",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 3, 1),
            )
        )
        .returning(Dormitory)
    )
    b_lis, b_opo = await pool.all(
        pg.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=lisbon.dormitory_id,
                    primary_guest_id=guests[0].guest_id,
                    stay=pg.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
                    reference_code="REV-LIS-1",
                ),
                Booking(
                    dormitory_id=porto.dormitory_id,
                    primary_guest_id=guests[2].guest_id,
                    stay=pg.Range(lower=date(2026, 7, 2), upper=date(2026, 7, 5)),
                    reference_code="REV-OPO-1",
                ),
            ],
        ).returning(Booking)
    )
    await pool.execute(
        pg.insert_many(
            Charge,
            [
                Charge(
                    booking_id=b_lis.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Savanna suite",
                    quantity=3,
                    unit_price=Decimal("120.00"),
                ),
                Charge(
                    booking_id=b_lis.booking_id,
                    charge_kind_type_id=ChargeKind.PEANUT_BAR,
                    description="Roasted peanuts",
                    quantity=4,
                    unit_price=Decimal("10.00"),
                ),
                Charge(
                    booking_id=b_opo.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Mammoth loft",
                    quantity=2,
                    unit_price=Decimal("220.00"),
                ),
                Charge(
                    booking_id=b_opo.booking_id,
                    charge_kind_type_id=ChargeKind.MUD_SPA,
                    description="Douro river mud bath",
                    quantity=1,
                    unit_price=Decimal("90.00"),
                ),
            ],
        )
    )
```
<!-- /dorm:code -->

## 2. `ROLLUP`, `FILTER`, window frames, and `QUALIFY`

Now both reports run directly on PostgreSQL in two crisp typed queries — zero raw SQL strings:

<!-- dorm:code analytics_revenue_report#run_revenue_reports -->
```python title="examples/173_analytics_revenue_report.py · run_revenue_reports" hl_lines="22 26 27 28 64 67 68"
async def run_revenue_reports(pool: pg.Pool) -> None:
    # 1. ROLLUP + GROUPING + FILTER (WHERE ...) computes city subtotals and grand total in 1 query.
    peanut_rev = (
        pg.sum(Charge.amount)
        .filter(Charge.charge_kind_type_id == ChargeKind.PEANUT_BAR)
        .alias("peanut_rev")
    )
    rollup_q = (
        pg.select(Charge)
        .join(Booking, require_using=True)
        .join(Dormitory, require_using=True)
        .columns(
            Dormitory.city,
            pg.grouping(Dormitory.city).alias("is_total"),
            pg.sum(Charge.amount).alias("gross"),
            peanut_rev,
        )
        .group_by(pg.rollup(Dormitory.city))
        .order_by(pg.col_ref("is_total").asc(), Dormitory.city.asc(nulls_last=True))
    )
    print("ROLLUP revenue by city:")
    # => ROLLUP revenue by city:
    for city, is_total, gross, peanuts in await pool.all(rollup_q):
        label = "ALL CITIES" if is_total else city
        print(f"  {label}: gross=EUR {gross}, peanuts=EUR {peanuts or Decimal('0.00')}")
        # =>   Lisbon: gross=EUR 400.00, peanuts=EUR 40.00
        # =>   Porto: gross=EUR 530.00, peanuts=EUR 0.00
        # =>   ALL CITIES: gross=EUR 930.00, peanuts=EUR 40.00

    # 2. Window functions + running frame + CASE + .qualify(rn == 1) for top charge per city.
    rn = (
        pg.row_number()
        .over(
            partition_by=[Dormitory.city],
            order_by=[Charge.amount.desc(), Charge.charge_id.asc()],
        )
        .alias("rn")
    )
    running_city = (
        pg.sum(Charge.amount)
        .over(
            partition_by=[Dormitory.city],
            order_by=[Charge.amount.desc(), Charge.charge_id.asc()],
            frame=pg.rows_between(
                pg.enums.FrameBoundKind.UNBOUNDED_PRECEDING, pg.enums.FrameBoundKind.CURRENT_ROW
            ),
        )
        .alias("running")
    )
    bucket = pg.case(
        (Charge.amount >= Decimal("200.00"), "mammoth_ticket"),
        else_="regular_ticket",
    ).alias("bucket")

    top_q = (
        pg.select(Charge)
        .join(Booking, require_using=True)
        .join(Dormitory, require_using=True)
        .columns(Dormitory.city, Charge.description, Charge.amount, bucket, rn, running_city)
        .qualify(rn == 1)
        .order_by(Dormitory.city.asc())
    )
    print("Top charge per city (QUALIFY rn = 1):")
    # => Top charge per city (QUALIFY rn = 1):
    for top_city, desc, amount, tier, _, run_tot in await pool.all(top_q):
        print(f"  {top_city}: {desc} = EUR {amount} [{tier}] (running={run_tot})")
        # =>   Lisbon: Savanna suite = EUR 360.00 [mammoth_ticket] (running=360.00)
        # =>   Porto: Mammoth loft = EUR 440.00 [mammoth_ticket] (running=440.00)
```
<!-- /dorm:code -->

**What just happened**

- `pg.sum(Charge.amount).filter(Charge.kind == ChargeKind.PEANUT_BAR)` compiles to PostgreSQL's crisp SQL-standard `sum(charge.amount) FILTER (WHERE charge.kind = $1)` — no ugly `sum(CASE WHEN ...)` boilerplate.
- `.group_by(pg.rollup(Dormitory.city))` computes per-city rows **plus** the `ALL CITIES` grand total in a single scan. `pg.grouping(Dormitory.city)` returns `1` on the rollup subtotal row and `0` on real cities, so you never confuse a grand total with a `NULL` city!
- In the second query, `pg.row_number().over(partition_by=[Dormitory.city], ...)` ranks charges within each city, while `pg.sum(Charge.amount).over(..., frame=pg.rows_between(pg.enums.FrameBoundKind.UNBOUNDED_PRECEDING, pg.enums.FrameBoundKind.CURRENT_ROW))` maintains a running city total.
- `.qualify(rn == 1)` keeps only the top charge per city! Because PostgreSQL does not have native `QUALIFY` syntax yet, pgdorm's Rust compiler automatically wraps the window query in a clean subquery (`SELECT * FROM (...) AS _q WHERE "rn" = $1`) so your Python stays flat and readable.

Look at the actual `ROLLUP` SQL PostgreSQL received:

<!-- dorm:sql analytics_revenue_report match="ROLLUP" -->
```sql
-- captured live from PostgreSQL · examples/__wire__/analytics_revenue_report.sql
SELECT dormitory.city, grouping(dormitory.city) AS is_total, sum(charge.amount) AS gross, sum(charge.amount) FILTER (WHERE charge.charge_kind_type_id = $1) AS peanut_rev
FROM front_desk.charge
JOIN front_desk.booking USING (booking_id)
JOIN core.dormitory USING (dormitory_id)
GROUP BY ROLLUP (dormitory.city)
ORDER BY is_total ASC, dormitory.city ASC NULLS LAST;
```
<!-- /dorm:sql -->

> [!TIP]
> **🦀 Ferris' basement: how `.qualify()` compiles cleanly on PostgreSQL**
>
> SQL evaluates `WHERE` *before* window functions (`row_number()`, `rank()`, `lag()`), so you can't write `WHERE row_number() OVER (...) = 1` directly in PostgreSQL. `.qualify(rn == 1)` gives you the ergonomic single-level API while the Rust compiler lowers it into a derived table with the exact outer `WHERE` predicate and preserved `ORDER BY`.

## What PostgreSQL actually received

<!-- dorm:wire analytics_revenue_report -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 89 statements in 10 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 79 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS housekeeping;
CREATE SCHEMA IF NOT EXISTS front_desk;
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
CREATE TABLE IF NOT EXISTS core.charge_kind_type (
  charge_kind_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_wumoiojt PRIMARY KEY (charge_kind_type_id),
  CONSTRAINT uq_goztnivt UNIQUE (code)
);
INSERT INTO core.charge_kind_type (charge_kind_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (charge_kind_type_id) DO NOTHING;
-- → 4 affected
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
CREATE TABLE IF NOT EXISTS core.task_kind_type (
  task_kind_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_umkvyitr PRIMARY KEY (task_kind_type_id),
  CONSTRAINT uq_saqyhgcl UNIQUE (code)
);
INSERT INTO core.task_kind_type (task_kind_type_id, code)
VALUES ($1, $2), ($3, $4)
ON CONFLICT (task_kind_type_id) DO NOTHING;
-- → 2 affected
CREATE TABLE IF NOT EXISTS front_desk.booking (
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
    REFERENCES front_desk.guest (guest_id) ON DELETE RESTRICT,
  CONSTRAINT fk_ehvcwbxj FOREIGN KEY (booking_status_type_id)
    REFERENCES core.booking_status_type (booking_status_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_yvntgxmo FOREIGN KEY (booking_channel_type_id)
    REFERENCES core.booking_channel_type (booking_channel_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ypybwupj
  ON front_desk.booking (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_anoydxhl
  ON front_desk.booking (primary_guest_id);
CREATE INDEX IF NOT EXISTS ix_mlojkudg
  ON front_desk.booking (booking_status_type_id);
CREATE INDEX IF NOT EXISTS ix_tzapozhe
  ON front_desk.booking (booking_channel_type_id);
CREATE TABLE IF NOT EXISTS front_desk.booking_guest (
  booking_guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  guest_id BIGINT NOT NULL,

  CONSTRAINT pk_hpkocowq PRIMARY KEY (booking_guest_id),
  CONSTRAINT uq_shpxujmv UNIQUE (booking_id, guest_id),
  CONSTRAINT fk_owzaamxo FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT fk_kmscejts FOREIGN KEY (guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_tkafqkqu
  ON front_desk.booking_guest (guest_id);
CREATE TABLE IF NOT EXISTS front_desk.charge (
  charge_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  charge_kind_type_id INTEGER NOT NULL,
  description TEXT NOT NULL,
  quantity SMALLINT NOT NULL DEFAULT 1,
  unit_price NUMERIC(10, 2) NOT NULL,
  amount NUMERIC(10, 2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL,

  CONSTRAINT pk_supbyifk PRIMARY KEY (charge_id),
  CONSTRAINT fk_jlslsoah FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT fk_jfqpchoa FOREIGN KEY (charge_kind_type_id)
    REFERENCES core.charge_kind_type (charge_kind_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ncwhvopn
  ON front_desk.charge (booking_id);
CREATE INDEX IF NOT EXISTS ix_mbrvrehx
  ON front_desk.charge (charge_kind_type_id);
CREATE TABLE IF NOT EXISTS front_desk.room_assignment (
  room_id BIGINT NOT NULL,
  stay DATERANGE NOT NULL,
  booking_id BIGINT NOT NULL,

  CONSTRAINT tp_wzmntgpa PRIMARY KEY (room_id, stay WITHOUT OVERLAPS),
  CONSTRAINT fk_dqbvthyd FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE CASCADE,
  CONSTRAINT fk_ihznyawr FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_xenndxug
  ON front_desk.room_assignment (room_id);
CREATE INDEX IF NOT EXISTS ix_jlmokwcq
  ON front_desk.room_assignment (booking_id);
CREATE TABLE IF NOT EXISTS front_desk.rate (
  rate_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  valid_during DATERANGE NOT NULL,
  nightly_price NUMERIC(10, 2) NOT NULL,

  CONSTRAINT pk_kxdoprrl PRIMARY KEY (rate_id),
  CONSTRAINT tu_wvgwespn UNIQUE (dormitory_id, room_category_type_id, valid_during WITHOUT OVERLAPS),
  CONSTRAINT fk_btvqvwgh FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_etpolqpn FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_peqsrvxp
  ON front_desk.rate (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_miunbiwb
  ON front_desk.rate (room_category_type_id);
CREATE TABLE IF NOT EXISTS front_desk.payment (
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
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT ck_yyagstqt CHECK ("payment_method_type_id" <> 1 OR ("card_last4" IS NOT NULL AND "iban" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck_ryntgacf CHECK ("payment_method_type_id" <> 2 OR ("iban" IS NOT NULL AND "card_last4" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck_lzbeeoik CHECK ("payment_method_type_id" <> 3 OR ("voucher_code" IS NOT NULL AND "card_last4" IS NULL AND "iban" IS NULL)),
  CONSTRAINT ck_atygaxke CHECK ("payment_method_type_id" IN (1, 2, 3))
);
CREATE INDEX IF NOT EXISTS ix_wiytzcyc
  ON front_desk.payment (payment_method_type_id);
CREATE INDEX IF NOT EXISTS ix_jxncxkqt
  ON front_desk.payment (booking_id);
CREATE TABLE IF NOT EXISTS housekeeping.task (
  task_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  task_kind_type_id INTEGER NOT NULL,
  room_id BIGINT NOT NULL,
  summary TEXT NOT NULL,
  claimed_by TEXT,
  done BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_gjebsfgw PRIMARY KEY (task_id),
  CONSTRAINT uq_zeycthav UNIQUE (task_id, task_kind_type_id),
  CONSTRAINT fk_mkqjrtgu FOREIGN KEY (task_kind_type_id)
    REFERENCES core.task_kind_type (task_kind_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_fhiwczny FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE CASCADE,
  CONSTRAINT ck_uriyjvsi CHECK ("task_kind_type_id" IN (1, 2))
);
CREATE INDEX IF NOT EXISTS ix_htrdtxsl
  ON housekeeping.task (task_kind_type_id);
CREATE INDEX IF NOT EXISTS ix_aedcgeqy
  ON housekeeping.task (room_id);
CREATE TABLE IF NOT EXISTS housekeeping.cleaning_task (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 1,
  extra_towels SMALLINT NOT NULL DEFAULT 2,
  peanut_refill_kg SMALLINT NOT NULL DEFAULT 5,

  CONSTRAINT pk_hbyqsjbo PRIMARY KEY (task_id),
  CONSTRAINT fk_raxruhzq FOREIGN KEY (task_id, task_kind_type_id)
    REFERENCES housekeeping.task (task_id, task_kind_type_id) ON DELETE CASCADE,
  CONSTRAINT ck_diblexrr CHECK ("task_kind_type_id" = 1)
);
CREATE TABLE IF NOT EXISTS housekeeping.maintenance_task (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 2,
  requires_welder BOOLEAN NOT NULL DEFAULT false,
  parts_cost NUMERIC(10, 2) NOT NULL DEFAULT 0.00,

  CONSTRAINT pk_slfxspyd PRIMARY KEY (task_id),
  CONSTRAINT fk_hdzbrrqh FOREIGN KEY (task_id, task_kind_type_id)
    REFERENCES housekeeping.task (task_id, task_kind_type_id) ON DELETE CASCADE,
  CONSTRAINT ck_zfbkqsie CHECK ("task_kind_type_id" = 2)
);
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
CREATE TABLE IF NOT EXISTS front_desk.rate_plan (
  rate_plan_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  name TEXT NOT NULL,

  CONSTRAINT pk_abnjqshx PRIMARY KEY (rate_plan_id),
  CONSTRAINT uq_awnvhyfg UNIQUE (dormitory_id, rate_plan_id),
  CONSTRAINT fk_elvzrytw FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS front_desk.stay_quote (
  stay_quote_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  guest_id BIGINT NOT NULL,
  rate_plan_id BIGINT,
  nightly_price NUMERIC(10, 2) NOT NULL,

  CONSTRAINT pk_bmyvcygw PRIMARY KEY (stay_quote_id),
  CONSTRAINT fk_jqmecpex FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_xoroudcc FOREIGN KEY (guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE CASCADE,
  CONSTRAINT fk_hrktuvvc FOREIGN KEY (dormitory_id, rate_plan_id)
    REFERENCES front_desk.rate_plan (dormitory_id, rate_plan_id) ON DELETE SET NULL (rate_plan_id)
);
CREATE INDEX IF NOT EXISTS ix_ydtaiehl
  ON front_desk.stay_quote (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_tfcotxaw
  ON front_desk.stay_quote (guest_id);
CREATE INDEX IF NOT EXISTS ix_lokjjkid
  ON front_desk.stay_quote (dormitory_id, rate_plan_id);
CREATE TABLE IF NOT EXISTS housekeeping.room_fixture (
  room_fixture_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  room_id BIGINT NOT NULL,
  installed_on DATE NOT NULL,

  CONSTRAINT pk_hzkuvfiz PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_nklxioli FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_hdookahg
  ON housekeeping.room_fixture (room_id);
CREATE TABLE IF NOT EXISTS housekeeping.bath (
  room_fixture_id BIGINT NOT NULL,
  capacity_liters INTEGER NOT NULL,

  CONSTRAINT pk_bmipkvya PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_aqeeuzqz FOREIGN KEY (room_fixture_id)
    REFERENCES housekeeping.room_fixture (room_fixture_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS housekeeping.mud_bath (
  room_fixture_id BIGINT NOT NULL,
  mud_temp_c SMALLINT NOT NULL,

  CONSTRAINT pk_cwvjowwn PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_mgvrgcea FOREIGN KEY (room_fixture_id)
    REFERENCES housekeeping.bath (room_fixture_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS housekeeping.trunk_shower (
  room_fixture_id BIGINT NOT NULL,
  nozzle_count SMALLINT NOT NULL,

  CONSTRAINT pk_yxcwxdua PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_wsbjlsvk FOREIGN KEY (room_fixture_id)
    REFERENCES housekeeping.room_fixture (room_fixture_id) ON DELETE CASCADE
);
CREATE OR REPLACE FUNCTION front_desk.immutable_reference_code_created_at_booking()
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
  BEFORE UPDATE ON front_desk.booking
  FOR EACH ROW
  EXECUTE FUNCTION front_desk.immutable_reference_code_created_at_booking();
CREATE OR REPLACE FUNCTION front_desk.stamp_updated_at_booking()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER tr_stamp_updated_at
  BEFORE INSERT OR UPDATE ON front_desk.booking
  FOR EACH ROW
  EXECUTE FUNCTION front_desk.stamp_updated_at_booking();
COMMIT;

-- … 10 more statements in examples/__wire__/analytics_revenue_report.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Computed conditional aggregates cleanly with `.filter(...)` (`FILTER (WHERE ...)`)
> - [x] Produced per-city subtotals and a grand total in one scan with `pg.rollup()` + `pg.grouping()`
> - [x] Ranked and accumulated per-partition running totals with `.over()` and `pg.rows_between()`
> - [x] Classified amounts with typed `pg.case(...)`
> - [x] Filtered window results cleanly with `.qualify(rn == 1)`

> [!TIP]
> **🧪 Try it yourself**
>
> Change `.qualify(rn == 1)` in `run_revenue_reports` to `.qualify(rn <= 2)` and watch how the running total column (`running`) accumulates across both charges in each city.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/analytics/test_rollup_and_grouping.py`](../../tests/integration/analytics/test_rollup_and_grouping.py) · [`tests/integration/analytics/test_windows_and_qualify.py`](../../tests/integration/analytics/test_windows_and_qualify.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** Combine inline `Select.qualify(...)` with `pg.cube(...)`, `pg.grouping_sets(...)`, and ordered-set aggregates like `percentile_cont` (`WITHIN GROUP`) — see the [Queries & DML Reference](../reference/queries-and-dml.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Madrid opens next quarter! Organize all dormitories into a European region tree (Europe → Iberia → Portugal → Lisbon Coast, etc.) and show me which regions don't have a hostel yet."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 10 · Harbour Wi-Fi](10_pipelining_prepared_stream.md) | [Chapter 12 · Mapping the Empire →](12_hierarchy_regions_cte.md) |
<!-- /dorm:nav -->

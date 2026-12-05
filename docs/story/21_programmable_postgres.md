# Chapter 21 — Programmable Postgres: Views, Functions & Triggers

<!-- dorm:hero -->
**Path 2 · Chapter 21** · 🕛 Year 2 · Ops · 10:00 · ⏱ 9 min read · 🥜🥜🥜◌◌

`pg.View / MaterializedView` · `@pg.function BEGIN ATOMIC` · `pg.plpgsql & pg.triggers.*` · `pool.refresh(concurrently=True)`

▶ Run it yourself: [`examples/246_programmable_postgres.py`](../../examples/246_programmable_postgres.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *The front desk wants live headcounts, finance wants fast revenue rollups, search needs accent-insensitive matching, and security refuses to let anyone log alerts against a closed shift.*
>
> **🐼 Panda (smug):** Easy! I'll copy-paste four helper functions into every microservice and hope nobody forgets to call them!
>
> **🦀 Ferris (worried):** Put the invariants where the data lives. PostgreSQL has views, materialized views, SQL-standard `BEGIN ATOMIC` functions, and PL/pgSQL triggers — and `pgdorm` compiles every one of them from typed Python.

## The mission

Move four cross-cutting database contracts out of fragile application glue and into PostgreSQL itself, with zero raw SQL strings:

1. **Views (`pg.View`)** — live, typed projections (`DormitoryHeadcount`) queried just like any table.
2. **Materialized views (`pg.MaterializedView`)** — pre-aggregated rollups (`DormitoryRevenue`) refreshed online with `pool.refresh(..., concurrently=True)`.
3. **Typed SQL functions (`@pg.function`)** — `BEGIN ATOMIC` lookups (`nightly_price`), `IMMUTABLE` expression-index wrappers (`immutable_unaccent` with `volatility_override` + GIN `gin_trgm_ops`), and `pgm.legacy_routines()` for brownfield `.sql` routines.
4. **Typed PL/pgSQL triggers (`@pg.trigger_function` & `pg.triggers.*`)** — one-line presets (`immutable_columns`, `stamp`, `forbid`) plus custom `pg.plpgsql` guards (`closed_shift_guard`).

## 1. Views & Materialized Views

`DormitoryHeadcount` is a standard `pg.View` over `front_desk.booking`; `DormitoryRevenue` is a `pg.MaterializedView` with a unique index on `dormitory_id` so PostgreSQL can execute `REFRESH MATERIALIZED VIEW CONCURRENTLY` without blocking readers:

<!-- dorm:schema DormitoryHeadcount, DormitoryRevenue -->
```python title="examples/schema/ · DormitoryHeadcount, DormitoryRevenue"
class DormitoryHeadcount(
    pg.View,
    schema="front_desk",
    comment="Active booking headcount per dormitory.",
):
    dormitory_id: Col[int]
    booking_count: Col[int]

    @classmethod
    def __query__(cls) -> pg.Select[object]:
        return (
            pg.select(Booking)
            .columns(
                Booking.dormitory_id,
                pg.count(Booking.booking_id).alias("booking_count"),
            )
            .group_by(Booking.dormitory_id)
        )


class DormitoryRevenue(
    pg.MaterializedView,
    schema="front_desk",
    comment="Materialized payment revenue rollup per dormitory.",
):
    dormitory_id: Col[int]
    payment_count: Col[int]
    total_revenue: Col[Money]

    @classmethod
    def __query__(cls) -> pg.Select[object]:
        return (
            pg.select(Booking)
            .join(Payment, via=Payment.booking_id)
            .columns(
                Booking.dormitory_id,
                pg.count(Payment.payment_id).alias("payment_count"),
                pg.sum(Payment.amount).alias("total_revenue"),
            )
            .group_by(Booking.dormitory_id)
        )

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.dormitory_id, unique=True),)
```
<!-- /dorm:schema -->

<!-- dorm:code programmable_postgres#query_views -->
```python title="examples/246_programmable_postgres.py · query_views" hl_lines="7 15"
async def query_views(pool: pg.Pool, dorm: Dormitory) -> None:
    # 1. Standard pg.View — always live, typed just like a table.
    headcount = await pool.one(
        pg.select(DormitoryHeadcount).where(DormitoryHeadcount.dormitory_id == dorm.dormitory_id)
    )
    print(f"view headcount: bookings={headcount.booking_count}")
    # => view headcount: bookings=1

    # 2. pg.MaterializedView — refreshed online with CONCURRENTLY using its unique index.
    await pool.refresh(DormitoryRevenue, concurrently=True)
    rev = await pool.one(
        pg.select(DormitoryRevenue).where(DormitoryRevenue.dormitory_id == dorm.dormitory_id)
    )
    print(f"matview revenue: payments={rev.payment_count} total={rev.total_revenue}")
    # => matview revenue: payments=1 total=126.00
```
<!-- /dorm:code -->

## 2. Typed SQL Functions (`@pg.function`)

`@pg.function` compiles Python expressions into PostgreSQL SQL-standard functions (`BEGIN ATOMIC ... END` for query bodies, or inline expressions for scalar wrappers).

- `immutable_unaccent` wraps `public.unaccent` with an explicit `volatility_override` so it can power the GIN `gin_trgm_ops` expression index on `Guest.last_name`.
- `nightly_price` compiles a typed `pg.scalar(pg.select(Rate)...)` query into a `STABLE PARALLEL SAFE` `BEGIN ATOMIC` function.
- For existing brownfield `.sql` routines that you aren't ready to port yet, `pgm.legacy_routines("routines.sql", depends_on=(Guest,))` tracks them by checksum inside `pgdorm.migrate`.

<!-- dorm:schema immutable_unaccent, nightly_price -->
```python title="examples/schema/ · immutable_unaccent, nightly_price"
@pg.function(
    schema="front_desk",
    volatility=pg.enums.Volatility.IMMUTABLE,
    parallel=pg.enums.Parallel.SAFE,
    strict=True,
    volatility_override="unaccent dictionary is pinned to public.unaccent",
)
def immutable_unaccent(value: pg.Arg[str]) -> str:
    return pg.func("public.unaccent", pg.lit("public.unaccent"), value, returns=str)  # ty: ignore[invalid-explicit-return]


@pg.function(
    schema="front_desk",
    volatility=pg.enums.Volatility.STABLE,
    parallel=pg.enums.Parallel.SAFE,
)
def nightly_price(dorm_id: pg.Arg[int], stay_date: pg.Arg[date]) -> Decimal | None:
    return pg.scalar(  # ty: ignore[invalid-explicit-return]
        pg.select(Rate)
        .columns(Rate.nightly_price)
        .where(pg.and_(Rate.dormitory_id == dorm_id, Rate.valid_during.contains(stay_date)))
        .limit(1)
    )
```
<!-- /dorm:schema -->

<!-- dorm:code programmable_postgres#call_sql_functions -->
```python title="examples/246_programmable_postgres.py · call_sql_functions" hl_lines="7 12"
async def call_sql_functions(pool: pg.Pool, dorm: Dormitory) -> None:
    # 3. @pg.function immutable_unaccent (backed by GIN gin_trgm_ops expression index).
    matched = await pool.one(
        pg.select(Guest).where(immutable_unaccent(Guest.last_name) == immutable_unaccent("Muller"))
    )
    print(f"accent-insensitive match: {matched.full_name}")
    # => accent-insensitive match: Hanna Müller

    # 4. @pg.function nightly_price (BEGIN ATOMIC SQL-standard function).
    price = (await pool.one(pg.select_expr(nightly_price(dorm.dormitory_id, date(2025, 6, 15)))))[0]
    print(f"nightly_price(2025-06-15): {price}")
    # => nightly_price(2025-06-15): 42.00
```
<!-- /dorm:code -->

## 3. Typed PL/pgSQL Triggers & Presets

`pgdorm` ships zero-boilerplate trigger presets under `pg.triggers.*` (`immutable_columns`, `stamp`, `forbid`) and a typed `pg.plpgsql` AST for custom `@pg.trigger_function` guards like `closed_shift_guard` on `SecurityDeskLog`:

<!-- dorm:schema SecurityShift, closed_shift_guard -->
```python title="examples/schema/ · SecurityShift, closed_shift_guard"
class SecurityShift(SecurityTable):
    """A security-desk shift; once `closed_at` is set, desk logs cannot cite its `shift_code`."""

    security_shift_id: Col[int] = pg.pk(default=pg.identity())
    shift_code: Col[Code] = pg.col(unique=True)
    closed_at: Col[datetime | None] = pg.col(default=None)


@pg.trigger_function(schema="security")
def closed_shift_guard(tg: pg.TriggerContext[SecurityDeskLog]) -> pg.plpgsql.Body:
    closed_shift = pg.select(SecurityShift).where(
        (SecurityShift.shift_code == tg.new.shift_code) & SecurityShift.closed_at.is_not_null()
    )
    return pg.plpgsql.block(
        pg.plpgsql.if_(
            pg.exists(closed_shift),
            pg.plpgsql.raise_exception(
                "cannot log against a closed security shift",
                errcode="restrict_violation",
            ),
        ),
        pg.plpgsql.return_(tg.new),
    )
```
<!-- /dorm:schema -->

<!-- dorm:code programmable_postgres#exercise_triggers -->
```python title="examples/246_programmable_postgres.py · exercise_triggers" hl_lines="11 33 71"
async def exercise_triggers(pool: pg.Pool, dorm: Dormitory, guest: Guest, booking: Booking) -> None:
    # 5. pg.triggers.immutable_columns blocks mutating Booking.reference_code.
    try:
        await pool.execute(
            pg.update(Booking)
            .set(reference_code="TAMPERED")
            .where(Booking.booking_id == booking.booking_id)
        )
    except pg.PostgresError as exc:
        print(f"immutable_columns blocked: {exc.sqlstate}")
        # => immutable_columns blocked: 23001

    # 6. pg.triggers.forbid makes GuestReviewArchive strictly append-only.
    archived = await pool.one(
        pg.insert(GuestReviewArchive)
        .values(
            GuestReviewArchive(
                guest_id=guest.guest_id,
                title="Great bunks",
                score=Decimal("5.0"),
            )
        )
        .returning(GuestReviewArchive)
    )
    try:
        await pool.execute(
            pg.delete(GuestReviewArchive).where(
                GuestReviewArchive.guest_review_archive_id == archived.guest_review_archive_id
            )
        )
    except pg.PostgresError as exc:
        print(f"forbid archive delete: {exc.sqlstate}")
        # => forbid archive delete: 23001

    # 7. @pg.trigger_function closed_shift_guard (pg.plpgsql) guards SecurityAlert.
    shift = await pool.one(
        pg.insert(SecurityShift)
        .values(SecurityShift(shift_code="NIGHT-01"))
        .returning(SecurityShift)
    )
    await pool.execute(
        pg.insert(SecurityAlert).values(
            SecurityAlert(
                wing="NORTH",
                dormitory_id=dorm.dormitory_id,
                logged_by="Ferris",
                shift_code=shift.shift_code,
                message="Gate latch checked",
            )
        )
    )
    await pool.execute(
        pg.update(SecurityShift)
        .set(closed_at=datetime(2025, 6, 11, 6, 0, tzinfo=UTC))
        .where(SecurityShift.security_shift_id == shift.security_shift_id)
    )
    try:
        await pool.execute(
            pg.insert(SecurityAlert).values(
                SecurityAlert(
                    wing="NORTH",
                    dormitory_id=dorm.dormitory_id,
                    logged_by="Panda",
                    shift_code=shift.shift_code,
                    message="Late entry after shift closed",
                )
            )
        )
    except pg.PostgresError as exc:
        print(f"closed_shift_guard blocked: {exc.sqlstate}")
        # => closed_shift_guard blocked: 23001
```
<!-- /dorm:code -->

## What PostgreSQL actually received

<!-- dorm:wire programmable_postgres -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 85 statements in 21 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 64 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;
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
CREATE OR REPLACE VIEW front_desk.dormitory_headcount AS
SELECT dormitory_id, count(booking_id) AS booking_count
FROM front_desk.booking
GROUP BY dormitory_id;
COMMENT ON VIEW front_desk.dormitory_headcount IS 'Active booking headcount per dormitory.';
CREATE MATERIALIZED VIEW front_desk.dormitory_revenue AS
SELECT booking.dormitory_id, count(payment.payment_id) AS payment_count, sum(payment.amount) AS total_revenue
FROM front_desk.booking
JOIN front_desk.payment USING (booking_id)
GROUP BY booking.dormitory_id
WITH DATA;
CREATE UNIQUE INDEX IF NOT EXISTS ix_ezptwghz
  ON front_desk.dormitory_revenue (dormitory_id);
COMMENT ON MATERIALIZED VIEW front_desk.dormitory_revenue IS 'Materialized payment revenue rollup per dormitory.';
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
COMMIT;

-- … 21 more statements in examples/__wire__/programmable_postgres.sql
```

</details>
<!-- /dorm:wire -->

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/view/test_view_live.py`](../../tests/integration/view/test_view_live.py) · [`tests/integration/routine/test_routine_pg.py`](../../tests/integration/routine/test_routine_pg.py) · [`tests/integration/trigger/test_trigger_pg.py`](../../tests/integration/trigger/test_trigger_pg.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 19 · Renovating While Open](19_online_migrations.md) | [Path 3 · Relational Modeling, Concurrency & Queues →](act2/index.md) |
<!-- /dorm:nav -->

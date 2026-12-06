# Chapter 21 — Programmable Postgres: Views, Functions & Triggers

<!-- dorm:hero -->
**Path 2 · Chapter 21** · 🕛 Year 2 · Ops · 10:00 · ⏱ 9 min read · 🥜🥜🥜◌◌

`pg.View / MaterializedView` · `@pg.function BEGIN ATOMIC` · `pg.plpgsql & pg.triggers.*` · `pool.refresh(concurrently=True)`

▶ Run it yourself: [`examples/programmable_postgres.py`](../../examples/programmable_postgres.py)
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

`DormitoryHeadcount` is a standard `pg.View` over `desk.booking`; `DormitoryRevenue` is a `pg.MaterializedView` with a unique index on `dormitory_id` so PostgreSQL can execute `REFRESH MATERIALIZED VIEW CONCURRENTLY` without blocking readers:

<!-- dorm:schema DormitoryHeadcount, DormitoryRevenue -->
```python title="examples/schema/ · DormitoryHeadcount, DormitoryRevenue"
class DormitoryHeadcount(
    pg.View,
    schema="desk",
    comment="Active booking headcount per dormitory.",
):
    dormitory_id: Col[int]
    booking_count: Col[int]

    @classmethod
    def __query__(cls) -> pgt.Select[object]:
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
    schema="desk",
    comment="Materialized payment revenue rollup per dormitory.",
):
    dormitory_id: Col[int]
    payment_count: Col[int]
    total_revenue: Col[Money]

    @classmethod
    def __query__(cls) -> pgt.Select[object]:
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
```python title="examples/programmable_postgres.py · query_views" hl_lines="7 15"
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
    schema="desk",
    volatility=pg.enums.Volatility.IMMUTABLE,
    parallel=pg.enums.Parallel.SAFE,
    strict=True,
    volatility_override="unaccent dictionary is pinned to public.unaccent",
    extensions=("unaccent",),
)
def immutable_unaccent(value: pg.Arg[str]) -> str:
    return pg.func("public.unaccent", pg.lit("public.unaccent"), value, returns=str)  # ty: ignore[invalid-explicit-return]


@pg.function(
    schema="desk",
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
```python title="examples/programmable_postgres.py · call_sql_functions" hl_lines="7 12"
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
```python title="examples/programmable_postgres.py · exercise_triggers" hl_lines="11 33 71"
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
<summary>🔭 What PostgreSQL received: 17 statements in 17 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 68 statements omitted · full transcript in examples/__wire__/programmable_postgres.sql

-- ── round trip 1 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 2 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 3 ──
INSERT INTO desk.rate (dormitory_id, room_category_type_id, valid_during, nightly_price)
VALUES ($1, $2, $3, $4);
-- → 1 affected

-- ── round trip 4 ──
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at;
-- → 1 row

-- ── round trip 5 ──
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, paid_at, card_last4)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 6 ──
SELECT dormitory_id, booking_count
FROM desk.dormitory_headcount
WHERE dormitory_id = $1;
-- → 1 row

-- ── round trip 7 ──
REFRESH MATERIALIZED VIEW CONCURRENTLY desk.dormitory_revenue;

-- ── round trip 8 ──
SELECT dormitory_id, payment_count, total_revenue
FROM desk.dormitory_revenue
WHERE dormitory_id = $1;
-- → 1 row

-- ── round trip 9 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
WHERE desk.immutable_unaccent(last_name) = desk.immutable_unaccent($1);
-- → 1 row

-- ── round trip 10 ──
SELECT desk.nightly_price($1, $2);
-- → 1 row

-- ── round trip 11 ──
UPDATE desk.booking
SET
  reference_code = $1,
  updated_at = now()
WHERE booking_id = $2;
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23001

-- ── round trip 12 ──
INSERT INTO desk.guest_review_archive (guest_id, title, score)
VALUES ($1, $2, $3)
RETURNING guest_review_archive_id, guest_id, title, score, archived_at;
-- → 1 row

-- ── round trip 13 ──
DELETE FROM desk.guest_review_archive
WHERE guest_review_archive_id = $1;
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23001

-- ── round trip 14 ──
INSERT INTO security.security_shift (shift_code, closed_at)
VALUES ($1, $2)
RETURNING security_shift_id, shift_code, closed_at;
-- → 1 row

-- ── round trip 15 ──
INSERT INTO security.security_alert (logged_by, shift_code, wing, dormitory_id, message)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 16 ──
UPDATE security.security_shift
SET closed_at = $1
WHERE security_shift_id = $2;
-- → 1 affected

-- ── round trip 17 ──
INSERT INTO security.security_alert (logged_by, shift_code, wing, dormitory_id, message)
VALUES ($1, $2, $3, $4, $5);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23001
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

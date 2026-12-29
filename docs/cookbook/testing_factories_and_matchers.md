# Zero-Mock Testing: Factories, Matchers & Guardrails

**Problem:** Testing a real multi-table PostgreSQL service usually breaks down in two places: seeding a valid foreign-key graph takes dozens of lines of fragile setup boilerplate, and verifying a nested response graph turns into twenty brittle `assert` statements — tempting teams to mock the database layer instead and miss real SQL, index, constraint, and redaction bugs.

[Chapter 20 — Testing Your App](../story/20_testing_your_app.md) introduces the core `pgdorm.testing` building blocks (`TestDB`, `TemplateDatabase`, `isolated_db`, `make_db_fixtures`, `compile_query`, and `pool.explain()`). This recipe puts the full testing workflow together on a real multi-table Elephant Dormitory booking & folio service with **zero mocks**:

- **Graph-aware test factories** (`make_factory`, `create`, `build`, `create_many`, `build_many`, `use=`) resolve foreign-key DAGs topologically, collapse diamond ancestors onto one shared parent row, bind composite FKs and single-table inheritance (STI) variants automatically, skip `BEGIN`/`COMMIT` on 1-RTT parentless inserts, and pause SQL branch coverage automatically during fixture setup.
- **Composable subtree matchers** (`assert_matches`, `instance_of`, `unordered`, `contains`, `~contains`, `is_`, `ne`, `has_length`, `each`, `ge`, `gt`) assert an entire nested `.include(...).into(BaseModel)` response graph, polymorphic STI rows, exact `TypeTable` singleton identity, and `secret=True` JSON redaction in one readable tree.
- **Production guardrails in the same test flow**: assert hard 1-RTT `pool.trace()` budgets, 100% live structural SQL AST branch coverage with `sql_coverage()` + `assert_sql_cov(...)`, and index-backed query plans across the service corpus with `vet_plans(..., policy=pgd.ExplainPolicy(forbid_seq_scan=True))`.

> [!TIP]
> **Optional test extra**
>
> Install the testing extra (`uv add --dev "pgdorm[testing]"`) to use `pgdorm.testing` alongside `pytest`, and pair this recipe with `make_db_fixtures(SCHEMA)` in `tests/conftest.py` (see [Chapter 20](../story/20_testing_your_app.md#1-per-test-schema-isolation-in-one-container) and the [Typing & Testing Reference](../reference/typing-and-testing.md)).

---

## 1. The multi-table service under test

Our front-desk folio service returns a typed `BookingFolio` projection combining `Booking`, `Dormitory`, an aliased `LeadGuest`, an optional `Room` (joined through `RoomAssignment`), M:N `companions` (`Guest` through `BookingGuest`), and 1:N polymorphic STI `payments` (`BankTransfer` / `CardPayment`) in one round trip — alongside a tenant-safe composite-FK quote query (`StayQuote -> RatePlan`):

<!-- dorm:code cookbook_testing_factories_and_matchers#BookingFolio -->
```python title="examples/cookbook_testing_factories_and_matchers.py · BookingFolio"
class BookingFolio(BaseModel):
    booking: Booking
    dormitory: Dormitory
    lead: Guest
    room: Room | None
    companions: list[Guest]
    payments: list[Payment]
```
<!-- /dorm:code -->

<!-- dorm:code cookbook_testing_factories_and_matchers#active_folios_query -->
```python title="examples/cookbook_testing_factories_and_matchers.py · active_folios_query"
def active_folios_query(dormitory_id: int) -> Select[BookingFolio]:
    # Load active bookings, room assignments, M:N companions, and STI payments in 1 RTT.
    return (
        pgd.select(Booking)
        .join(Dormitory)
        .join(LeadGuest, via=Booking.primary_guest_id)
        .left_join(RoomAssignment)
        .left_join(Room, via=RoomAssignment.room_id)
        .include(
            pgd.include(
                Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name.asc()
            )
        )
        .include(pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()))
        .where(
            (Booking.dormitory_id == dormitory_id)
            & (Booking.booking_status_type_id != BookingStatus.CANCELLED)
        )
        .order_by(Booking.reference_code.asc())
        .tag("desk.active_folios")
        .into(BookingFolio)
    )
```
<!-- /dorm:code -->

<!-- dorm:code cookbook_testing_factories_and_matchers#dorm_quotes_query -->
```python title="examples/cookbook_testing_factories_and_matchers.py · dorm_quotes_query"
def dorm_quotes_query(dormitory_id: int) -> Select[QuoteSummary]:
    # Join StayQuote to RatePlan via the tenant-safe composite FK (dormitory_id, rate_plan_id).
    return (
        pgd.select(StayQuote)
        .join(RatePlan, require_using=True)
        .join(Guest)
        .where(StayQuote.dormitory_id == dormitory_id)
        .order_by(StayQuote.stay_quote_id.asc())
        .tag("desk.dorm_quotes")
        .into(QuoteSummary)
    )
```
<!-- /dorm:code -->

---

## 2. Seed the entire FK graph with graph-aware factories

Instead of hand-wiring `Region`, `Dormitory`, `Room`, `Guest`, `Booking`, `RoomAssignment`, `BookingGuest`, `RatePlan`, `StayQuote`, and polymorphic `Payment` rows column by column, `pgdorm.testing` factories inspect your `pgd.Table` schema metadata and synthesize valid non-overlapping values, unique keys, and parent dependencies automatically:

- **`build(...)` and `build_many(...)`** synthesize valid unsaved `pgd.Table` rows synchronously with zero database I/O — ideal for pure-Python unit assertions or feeding straight into 1-RTT `pool.insert_many(...)`.
- **1-RTT parentless `create(...)`** detects when no missing required FK parents need to be inserted and executes a single `INSERT ... RETURNING` with no transaction wrapper.
- **Nested self-FK and role-named overrides** (`region={"code": "PT", "parent_region": {"code": "EU"}}`, `primary_guest=lead`) build arbitrary parent hierarchies inline.
- **`use=` and automatic diamond sharing**: passing `use=lisbon` anchors every ancestor edge targeting `Dormitory` (including composite-FK `StayQuote -> RatePlan`), and creating a standalone `RoomAssignment` automatically shares **one** `Dormitory` across both `Room` and `Booking`.

<!-- dorm:code cookbook_testing_factories_and_matchers#seed_folio_scenario -->
```python title="examples/cookbook_testing_factories_and_matchers.py · seed_folio_scenario" hl_lines="93"
async def seed_folio_scenario(pool: pgd.Pool) -> Dormitory:
    # 1. Pure-Python build() validates unsaved models instantaneously with zero DB round trips.
    preview = build(Guest, first_name="Maya", last_name="Savanna")
    assert_matches(preview, first_name="Maya", email=contains("@example.test") & ~contains(" "))

    # 2. Parentless create() skips BEGIN/COMMIT and finishes in 1 RTT.
    async with pool.trace() as tr_fast:
        lead = await create(
            pool,
            Guest,
            first_name="Jumbo",
            last_name="Tagus",
            loyalty_tier_type_id=LoyaltyTier.GOLD,
            peanut_points=420,
        )
    assert tr_fast.rtts == 1

    # 3. Nested self-FK chain (Region EU -> PT -> Dormitory) + batch build_many() companions.
    lisbon = await create(
        pool,
        Dormitory,
        code="LIS",
        name="Lisbon Trunk House",
        city="Lisbon",
        country="PT",
        region={
            "code": "PT",
            "name": "Portugal",
            "parent_region": {"code": "EU", "name": "Europe"},
        },
    )
    guest_f = make_factory(Guest, defaults=lambda n: {"country": "PT", "peanut_points": 100 * n})
    companions = await pool.insert_many(
        guest_f.build_many(
            [
                {"first_name": "Pip", "last_name": "Sintra"},
                {"first_name": "Babar", "last_name": "Douro"},
            ]
        )
    )

    # 4. Multi-table Lisbon folio: shared use=lisbon, role-named primary_guest, STI, composite FK.
    vip_booking, _wait_booking, _void_booking = await make_factory(Booking).create_many(
        pool,
        [
            {
                "reference_code": "LIS-VIP-01",
                "stay": pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 5)),
            },
            {"reference_code": "LIS-WAIT-02"},
            {
                "reference_code": "LIS-VOID-03",
                "booking_status_type_id": BookingStatus.CANCELLED,
            },
        ],
        use=lisbon,
        primary_guest=lead,
    )
    await create(
        pool,
        RoomAssignment,
        use=(lisbon, vip_booking),
        room={
            "number": "304",
            "room_category_type_id": RoomCategory.PENTHOUSE,
            "amenities": ["mud_bath", "reinforced_floor"],
        },
    )
    await make_factory(BookingGuest).create_many(
        pool, [{"guest": c} for c in companions], booking=vip_booking
    )
    await create(pool, BankTransfer, use=vip_booking, amount=Decimal("420.00"), iban=GUEST_IBAN)
    await create(pool, CardPayment, use=vip_booking, amount=Decimal("80.00"), card_last4="4242")
    await create(
        pool,
        StayQuote,
        use=(lisbon, lead),
        rate_plan={"name": "Summer Savanna"},
        nightly_price=Decimal("195.00"),
    )

    # 5. Diamond FK sharing: one call creates Room + Booking sharing ONE new Dormitory row.
    other_ra = await create(pool, RoomAssignment, booking={"reference_code": "OPO-01"})
    dorms = await pool.all(pgd.select(Dormitory).order_by(Dormitory.dormitory_id.asc()))
    regions = await pool.all(pgd.select(Region).order_by(Region.region_id.asc()))
    assert len(dorms) == 2
    assert other_ra.room_assignment_id > 0
    await create(pool, StayQuote, use=dorms[1], rate_plan={"name": "Porto Winter"})
    print(
        f"seeded graph: regions={[r.code for r in regions]} dorms={len(dorms)} "
        f"parentless_rtts={tr_fast.rtts}"
    )
    # => seeded graph: regions=['EU', 'PT'] dorms=2 parentless_rtts=1
    return lisbon
```
<!-- /dorm:code -->

---

## 3. Assert the nested graph, redaction, 1-RTT budget & 100% SQL coverage

Run the real service queries against PostgreSQL inside `sql_coverage()` and `pool.trace()`, then validate fleet-wide invariants (`each`), nested DTO + STI + `TypeTable` singleton identity (`instance_of`, `unordered`, `is_`, `ne`, `has_length`, `ge`, `gt`), automatic `secret=True` redaction (`contains("<redacted>") & ~contains(GUEST_IBAN)`), composite-FK joins, and 100% structural SQL branch coverage in one pass:

<!-- dorm:code cookbook_testing_factories_and_matchers#assert_folio_graph_and_coverage -->
```python title="examples/cookbook_testing_factories_and_matchers.py · assert_folio_graph_and_coverage" hl_lines="93"
async def assert_folio_graph_and_coverage(pool: pgd.Pool, lisbon: Dormitory) -> None:
    # Execute real service queries inside sql_coverage() + 1-RTT pool.trace().
    with sql_coverage() as cov:
        async with pool.trace() as tr:
            folios = await pool.all(active_folios_query(lisbon.dormitory_id))
        quotes = await pool.all(dorm_quotes_query(lisbon.dormitory_id))
    assert tr.rtts == 1

    # Assert fleet-wide invariants across every returned folio in one composable matcher.
    assert_matches(
        folios,
        has_length(2)
        & each(
            booking={"booking_status_type_id": ne(BookingStatus.CANCELLED)},
            dormitory={"code": "LIS", "country": "PT"},
            lead={"guest_id": gt(0), "loyalty_tier_type_id": is_(LoyaltyTier.GOLD)},
        ),
    )

    # Assert the entire nested graph, STI payments, TypeTable singletons, and empty joins at once.
    assert_matches(
        folios,
        [
            instance_of(
                BookingFolio,
                booking={
                    "reference_code": "LIS-VIP-01",
                    "booking_status_type_id": is_(BookingStatus.CONFIRMED),
                },
                lead={
                    "public_id": instance_of(UUID),
                    "peanut_points": ge(400),
                    "email": contains("@example.test") & ~contains(" "),
                },
                room={
                    "number": "304",
                    "room_category_type_id": is_(RoomCategory.PENTHOUSE),
                    "out_of_service": ne(True),
                    "amenities": has_length(2) & contains("mud_bath"),
                },
                companions=unordered([{"first_name": "Babar"}, {"first_name": "Pip"}]),
                payments=unordered(
                    [
                        instance_of(
                            BankTransfer,
                            payment_method_type_id=is_(PaymentMethod.TRANSFER),
                            amount=Decimal("420.00"),
                        ),
                        instance_of(
                            CardPayment,
                            payment_method_type_id=is_(PaymentMethod.CARD),
                            amount=Decimal("80.00"),
                            card_last4="4242",
                        ),
                    ]
                ),
            ),
            instance_of(
                BookingFolio,
                booking={"reference_code": "LIS-WAIT-02"},
                room=None,
                companions=[],
                payments=[],
            ),
        ],
    )

    # Verify secret=True redaction on serialized JSON and composite-FK quote projection.
    assert_matches(folios[0].model_dump_json(), contains("<redacted>") & ~contains(GUEST_IBAN))
    assert_matches(
        quotes,
        [
            instance_of(
                QuoteSummary,
                stay_quote={
                    "dormitory_id": lisbon.dormitory_id,
                    "nightly_price": Decimal("195.00"),
                },
                rate_plan={"dormitory_id": lisbon.dormitory_id, "name": "Summer Savanna"},
                guest={"first_name": "Jumbo"},
            )
        ],
    )

    # Assert 100% SQL AST branch coverage across both service queries (zero fixture pollution).
    report = cov.report()
    assert report.probe_error_queries == ()
    assert_sql_cov(report, fail_under=100.0)
    print(
        f"folios={len(folios)} rtts={tr.rtts} payments={len(folios[0].payments)} "
        f"quotes={len(quotes)} sql_cov={report.covered_branches}/{report.total_branches}"
    )
    # => folios=2 rtts=1 payments=2 quotes=1 sql_cov=18/18
```
<!-- /dorm:code -->

**Why zero mocks wins here**

- Every matcher diff reports exact field paths (`[0].payments[1].amount`, `[0].room.room_category_type_id`) instead of opaque boolean failures.
- `is_(BookingStatus.CONFIRMED)` and `is_(RoomCategory.PENTHOUSE)` verify exact `TypeTable` singleton identity rather than accidental integer equality.
- Because `assert_matches` pairs naturally with `sql_coverage()`, the test proves not only that the happy path hydrates cleanly, but that every `LEFT JOIN` matched/unmatched edge, lateral `.include(...)` collection, and `WHERE` branch actually executed in PostgreSQL — with zero fixture-seeding noise in the report (see the [SQL Branch Coverage Guide](../guide/sql-branch-coverage.md)).

---

## 4. Vet service query plans declaratively with `vet_plans()`

Finally, pass the service's query corpus through `vet_plans()` with `pgd.ExplainPolicy(forbid_seq_scan=True, forbid_temp_spill=True)`. PostgreSQL runs `EXPLAIN (GENERIC_PLAN, FORMAT JSON)` over every statement, fails loudly if any join or filter loses its index, and honors explicit `.allow_seq_scan(reason=...)` opt-outs on small catalog scans:

<!-- dorm:code cookbook_testing_factories_and_matchers#vet_service_plans -->
```python title="examples/cookbook_testing_factories_and_matchers.py · vet_service_plans" hl_lines="19"
async def vet_service_plans(pool: pgd.Pool, lisbon: Dormitory) -> None:
    # Vet every service query with EXPLAIN (GENERIC_PLAN) against an index-only policy.
    vet: VetReport = await vet_plans(
        pool,
        [
            active_folios_query(lisbon.dormitory_id),
            dorm_quotes_query(lisbon.dormitory_id),
            property_catalog_query(),
        ],
        policy=pgd.ExplainPolicy(forbid_seq_scan=True, forbid_temp_spill=True),
        options=pgd.ExplainOptions(generic_plan=True, disable_seqscan=True),
    )
    vet.assert_ok()
    assert_matches(vet, ok=True, checked=3, skipped_allow_seq_scan=1, violations=())
    print(
        f"plan vetting ok={vet.ok} checked={vet.checked} "
        f"opted_out={vet.skipped_allow_seq_scan} violations={len(vet.violations)}"
    )
    # => plan vetting ok=True checked=3 opted_out=1 violations=0
```
<!-- /dorm:code -->

---

## Live wire transcript

<!-- dorm:wire cookbook_testing_factories_and_matchers -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 39 statements in 32 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 2 · 2 statements pipelined ──
BEGIN;
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id, code, name, parent_region_id;
-- → 1 row

-- ── round trip 3 ──
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id, code, name, parent_region_id;
-- → 1 row

-- ── round trip 4 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 5 ──
COMMIT;

-- ── round trip 6 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11, u.c12, u.c13
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, ord)
ORDER BY u.ord
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 2 rows

-- ── round trip 7 · 2 statements pipelined ──
BEGIN;
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5
FROM unnest($1, $2, $3, $4, $5, $6) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, ord)
ORDER BY u.ord
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at;
-- → 3 rows

-- ── round trip 8 ──
COMMIT;

-- ── round trip 9 · 2 statements pipelined ──
BEGIN;
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
RETURNING room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service;
-- → 1 row

-- ── round trip 10 ──
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3)
RETURNING room_assignment_id, room_id, stay, booking_id;
-- → 1 row

-- ── round trip 11 ──
COMMIT;

-- ── round trip 12 · 2 statements pipelined ──
BEGIN;
INSERT INTO desk.booking_guest (booking_id, guest_id)
SELECT u.c0, u.c1
FROM unnest($1, $2) WITH ORDINALITY AS u(c0, c1, ord)
ORDER BY u.ord
RETURNING booking_guest_id, booking_id, guest_id;
-- → 2 rows

-- ── round trip 13 ──
COMMIT;

-- ── round trip 14 ──
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, iban)
VALUES ($1, $2, $3, $4)
RETURNING payment_id, payment_method_type_id, booking_id, amount, paid_at, iban;
-- → 1 row

-- ── round trip 15 ──
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, card_last4)
VALUES ($1, $2, $3, $4)
RETURNING payment_id, payment_method_type_id, booking_id, amount, paid_at, card_last4;
-- → 1 row

-- ── round trip 16 · 2 statements pipelined ──
BEGIN;
INSERT INTO desk.rate_plan (dormitory_id, name)
VALUES ($1, $2)
RETURNING rate_plan_id, dormitory_id, name;
-- → 1 row

-- ── round trip 17 ──
INSERT INTO desk.stay_quote (dormitory_id, guest_id, rate_plan_id, nightly_price)
VALUES ($1, $2, $3, $4)
RETURNING stay_quote_id, dormitory_id, guest_id, rate_plan_id, nightly_price;
-- → 1 row

-- ── round trip 18 ──
COMMIT;

-- ── round trip 19 · 2 statements pipelined ──
BEGIN;
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 20 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 21 ──
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at;
-- → 1 row

-- ── round trip 22 ──
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
RETURNING room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service;
-- → 1 row

-- ── round trip 23 ──
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3)
RETURNING room_assignment_id, room_id, stay, booking_id;
-- → 1 row

-- ── round trip 24 ──
COMMIT;

-- ── round trip 25 ──
SELECT dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
FROM core.dormitory
ORDER BY dormitory_id ASC;
-- → 2 rows

-- ── round trip 26 ──
SELECT region_id, code, name, parent_region_id
FROM core.region
ORDER BY region_id ASC;
-- → 2 rows

-- ── round trip 27 · 2 statements pipelined ──
BEGIN;
INSERT INTO desk.rate_plan (dormitory_id, name)
VALUES ($1, $2)
RETURNING rate_plan_id, dormitory_id, name;
-- → 1 row

-- ── round trip 28 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 29 ──
INSERT INTO desk.stay_quote (dormitory_id, guest_id, rate_plan_id, nightly_price)
VALUES ($1, $2, $3, $4)
RETURNING stay_quote_id, dormitory_id, guest_id, rate_plan_id, nightly_price;
-- → 1 row

-- ── round trip 30 ──
COMMIT;

-- ── round trip 31 ──
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT booking.booking_id AS _c0, booking.dormitory_id AS _c1, booking.primary_guest_id AS _c2, booking.booking_status_type_id AS _c3, booking.booking_channel_type_id AS _c4, booking.stay AS _c5, booking.reference_code AS _c6, booking.created_at AS _c7, booking.updated_at AS _c8, dormitory.dormitory_id AS _c9, dormitory.region_id AS _c10, dormitory.code AS _c11, dormitory.name AS _c12, dormitory.city AS _c13, dormitory.country AS _c14, dormitory.timezone AS _c15, dormitory.check_in AS _c16, dormitory.check_out AS _c17, dormitory.city_tax AS _c18, dormitory.opened_on AS _c19, lead.guest_id AS _c20, lead.public_id AS _c21, lead.email AS _c22, lead.first_name AS _c23, lead.last_name AS _c24, lead.full_name AS _c25, lead.species_type_id AS _c26, lead.phone AS _c27, lead.country AS _c28, lead.birth_date AS _c29, lead.loyalty_tier_type_id AS _c30, lead.peanut_points AS _c31, lead.reinforced_floor AS _c32, lead.extra_peanuts AS _c33, lead.mud_bath_access AS _c34, lead.pillow AS _c35, lead.marketing_opt_in AS _c36, lead.created_at AS _c37, room.room_id AS _c38, room.dormitory_id AS _c39, room.number AS _c40, room.floor AS _c41, room.room_category_type_id AS _c42, room.max_weight_kg AS _c43, room.max_guests AS _c44, room.amenities AS _c45, room.out_of_service AS _c46
  FROM desk.booking
  JOIN core.dormitory USING (dormitory_id)
  JOIN desk.guest AS lead ON booking.primary_guest_id = lead.guest_id
  LEFT JOIN desk.room_assignment USING (booking_id)
  LEFT JOIN ops.room USING (room_id)
  WHERE booking.dormitory_id = $1 AND booking.booking_status_type_id <> $2
)
SELECT _pgd_inc_base._c0, _pgd_inc_base._c1, _pgd_inc_base._c2, _pgd_inc_base._c3, _pgd_inc_base._c4, _pgd_inc_base._c5, _pgd_inc_base._c6, _pgd_inc_base._c7, _pgd_inc_base._c8, _pgd_inc_base._c9, _pgd_inc_base._c10, _pgd_inc_base._c11, _pgd_inc_base._c12, _pgd_inc_base._c13, _pgd_inc_base._c14, _pgd_inc_base._c15, _pgd_inc_base._c16, _pgd_inc_base._c17, _pgd_inc_base._c18, _pgd_inc_base._c19, _pgd_inc_base._c20, _pgd_inc_base._c21, _pgd_inc_base._c22, _pgd_inc_base._c23, _pgd_inc_base._c24, _pgd_inc_base._c25, _pgd_inc_base._c26, _pgd_inc_base._c27, _pgd_inc_base._c28, _pgd_inc_base._c29, _pgd_inc_base._c30, _pgd_inc_base._c31, _pgd_inc_base._c32, _pgd_inc_base._c33, _pgd_inc_base._c34, _pgd_inc_base._c35, _pgd_inc_base._c36, _pgd_inc_base._c37, _pgd_inc_base._c38, _pgd_inc_base._c39, _pgd_inc_base._c40, _pgd_inc_base._c41, _pgd_inc_base._c42, _pgd_inc_base._c43, _pgd_inc_base._c44, _pgd_inc_base._c45, _pgd_inc_base._c46, _inc_companions._a0, _inc_companions._a1, _inc_companions._a2, _inc_companions._a3, _inc_companions._a4, _inc_companions._a5, _inc_companions._a6, _inc_companions._a7, _inc_companions._a8, _inc_companions._a9, _inc_companions._a10, _inc_companions._a11, _inc_companions._a12, _inc_companions._a13, _inc_companions._a14, _inc_companions._a15, _inc_companions._a16, _inc_companions._a17, _inc_payments._a0, _inc_payments._a1, _inc_payments._a2, _inc_payments._a3, _inc_payments._a4, _inc_payments._a5, _inc_payments._a6, _inc_payments._a7
FROM _pgd_inc_base
LEFT JOIN (
  SELECT booking_guest.booking_id AS _k0, array_agg(guest.guest_id ORDER BY guest.first_name ASC) AS _a0, array_agg(guest.public_id ORDER BY guest.first_name ASC) AS _a1, array_agg(guest.email ORDER BY guest.first_name ASC) AS _a2, array_agg(guest.first_name ORDER BY guest.first_name ASC) AS _a3, array_agg(guest.last_name ORDER BY guest.first_name ASC) AS _a4, array_agg(guest.full_name ORDER BY guest.first_name ASC) AS _a5, array_agg(guest.species_type_id ORDER BY guest.first_name ASC) AS _a6, array_agg(guest.phone ORDER BY guest.first_name ASC) AS _a7, array_agg(guest.country ORDER BY guest.first_name ASC) AS _a8, array_agg(guest.birth_date ORDER BY guest.first_name ASC) AS _a9, array_agg(guest.loyalty_tier_type_id ORDER BY guest.first_name ASC) AS _a10, array_agg(guest.peanut_points ORDER BY guest.first_name ASC) AS _a11, array_agg(guest.reinforced_floor ORDER BY guest.first_name ASC) AS _a12, array_agg(guest.extra_peanuts ORDER BY guest.first_name ASC) AS _a13, array_agg(guest.mud_bath_access ORDER BY guest.first_name ASC) AS _a14, array_agg(guest.pillow ORDER BY guest.first_name ASC) AS _a15, array_agg(guest.marketing_opt_in ORDER BY guest.first_name ASC) AS _a16, array_agg(guest.created_at ORDER BY guest.first_name ASC) AS _a17
  FROM desk.booking_guest AS booking_guest
  JOIN desk.guest USING (guest_id)
  WHERE booking_guest.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY booking_guest.booking_id
) AS _inc_companions ON _inc_companions._k0 = _pgd_inc_base._c0
LEFT JOIN (
  SELECT payment.booking_id AS _k0, array_agg(payment.payment_id ORDER BY payment.payment_id ASC) AS _a0, array_agg(payment.payment_method_type_id ORDER BY payment.payment_id ASC) AS _a1, array_agg(payment.booking_id ORDER BY payment.payment_id ASC) AS _a2, array_agg(payment.amount ORDER BY payment.payment_id ASC) AS _a3, array_agg(payment.paid_at ORDER BY payment.payment_id ASC) AS _a4, array_agg(payment.card_last4 ORDER BY payment.payment_id ASC) AS _a5, array_agg(payment.iban ORDER BY payment.payment_id ASC) AS _a6, array_agg(payment.voucher_code ORDER BY payment.payment_id ASC) AS _a7
  FROM desk.payment AS payment
  WHERE payment.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY payment.booking_id
) AS _inc_payments ON _inc_payments._k0 = _pgd_inc_base._c0
ORDER BY _pgd_inc_base._c6 ASC
/* op:desk.active_folios */;
-- → 2 rows

-- ── round trip 32 ──
SELECT stay_quote.stay_quote_id, stay_quote.dormitory_id, stay_quote.guest_id, stay_quote.rate_plan_id, stay_quote.nightly_price, rate_plan.rate_plan_id, rate_plan.dormitory_id, rate_plan.name, guest.guest_id, guest.public_id, guest.email, guest.first_name, guest.last_name, guest.full_name, guest.species_type_id, guest.phone, guest.country, guest.birth_date, guest.loyalty_tier_type_id, guest.peanut_points, guest.reinforced_floor, guest.extra_peanuts, guest.mud_bath_access, guest.pillow, guest.marketing_opt_in, guest.created_at
FROM desk.stay_quote
JOIN desk.rate_plan USING (dormitory_id, rate_plan_id)
JOIN desk.guest USING (guest_id)
WHERE stay_quote.dormitory_id = $1
ORDER BY stay_quote.stay_quote_id ASC
/* op:desk.dorm_quotes */;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Migration Recovery & DualPool](migration-recovery-and-pgbouncer.md) |  |
<!-- /dorm:nav -->

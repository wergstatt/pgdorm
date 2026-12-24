# FastAPI Nested Table Projections & Typed CRUD Endpoints

> [!IMPORTANT]
> **Optional FastAPI + Pydantic integration**
>
> Core `pgdorm` has zero mandatory Python dependencies and never imports `pydantic` on startup. Every `pgd.Table`, `pgd.Create[T]`, and `pgd.Patch[T]` implements Pydantic v2's `__get_pydantic_core_schema__` lazily, so standard `pydantic.BaseModel` DTOs work out of the box once you install `pydantic` and `fastapi`:
>
> ```bash
> uv add "pgdorm[pydantic]" fastapi
> ```

**Problem:** Returning a joined `Booking` together with its `Dormitory`, aliased `lead` and optional `companion` `Guest`s, optional `Room` (joined through a `RoomAssignment` bridge), and polymorphic `Payment` — alongside `POST`, `PATCH`, and `DELETE` endpoints — usually forces you either to maintain sprawling hand-sliced row mappers or to sacrifice static type checking with dynamic model factories.

With `pgdorm`, you write **ordinary, 100% statically-typed `BaseModel` (or `@dataclass` / `NamedTuple`) classes** that embed `pgd.Table` fields directly:

- **Nested `pgd.Table` fields & `CROSS JOIN LATERAL` includes inside `.into(Model)`**: `BookingDetail` declares `booking: Booking`, `dormitory: Dormitory`, `lead: Guest`, `room: Room | None`, plus 1:N `payments: list[Payment]` and M:N `companions: list[Guest]` aggregated via isolated `CROSS JOIN LATERAL` `jsonb_agg(jsonb_build_array(...))` subqueries. Rust hydrates each table slice and lateral collection directly via `TableHydrationPlan::hydrate_row_at` in **1 RTT**, checks column OIDs once per result, skips scalar allocations for table slices, and omits unused bridge tables (`BookingGuest`, `RoomAssignment`) from `SELECT`.
- **Compile-time join guardrails**: `LEFT`/`RIGHT`/`FULL` joins (and inner joins chained after an outer join) require `T | None`; repeated table joins require `Table.alias(...)`; unjoined table fields fail with `QueryBuildError` before touching PostgreSQL.
- **Narrowed `Returning.into(Model)`**: `pgd.insert(T).values(body).returning(T).into(Receipt)` and `pgd.update(T).patch(body)...returning(T).into(Receipt)` automatically narrow `RETURNING` to the DTO's declared columns (supporting `extra="forbid"`, `@dataclass`, and `NamedTuple` with zero over-fetching).
- **Automatic `secret=True` redaction**: `BankTransfer.iban` (`secret=True`) hydrates polymorphically through `payment: Payment | None` and serializes as `"<redacted>"` in `model_dump_json()` and HTTP JSON responses.

---

## 1. Define statically-typed nested `BaseModel` DTOs and FastAPI routes

<!-- dorm:code cookbook_fastapi_nested_endpoints#build_fastapi_app -->
```python title="examples/cookbook_fastapi_nested_endpoints.py · build_fastapi_app"
def build_fastapi_app(pool: pgd.Pool) -> FastAPI:
    # Mount statically-typed FastAPI routes using pg.Create[T], pg.Patch[T], and .into(BaseModel).
    app = FastAPI(title="Elephant Dormitory API")

    @app.post("/guests", status_code=201)
    async def create_guest(body: pgd.Create[Guest]) -> GuestPublic:
        return await pool.one(pgd.insert(Guest).values(body).returning(Guest).into(GuestPublic))

    @app.post("/bookings", status_code=201)
    async def create_booking(body: pgd.Create[Booking]) -> BookingReceipt:
        return await pool.one(
            pgd.insert(Booking).values(body).returning(Booking).into(BookingReceipt)
        )

    @app.patch("/bookings/{booking_id}")
    async def patch_booking(booking_id: int, body: pgd.Patch[Booking]) -> BookingReceipt:
        return await pool.one(
            pgd.update(Booking)
            .patch(body)
            .where(Booking.booking_id == booking_id)
            .returning(Booking)
            .into(BookingReceipt)
        )

    @app.get("/bookings")
    async def list_bookings() -> list[BookingDetail]:
        return await pool.all(BOOKING_QUERY.into(BookingDetail))

    @app.delete("/bookings/{booking_id}")
    async def delete_booking(booking_id: int) -> BookingDeleted:
        return await pool.one(
            pgd.delete(Booking)
            .where(Booking.booking_id == booking_id)
            .returning(Booking.booking_id, Booking.reference_code)
            .into(BookingDeleted)
        )

    return app
```
<!-- /dorm:code -->

---

## 2. Verify live CRUD, nested Table hydration, redaction, and OpenAPI 3.1

<!-- dorm:code cookbook_fastapi_nested_endpoints#verify_fastapi_lifecycle -->
```python title="examples/cookbook_fastapi_nested_endpoints.py · verify_fastapi_lifecycle" hl_lines="12 37 94 96 101 105 114"
async def verify_fastapi_lifecycle(
    pool: pgd.Pool, lisbon: Dormitory, room: Room, jumbo: Guest
) -> None:
    # Exercise CRUD endpoints with TestClient, secret=True redaction, and OpenAPI 3.1 schemas.
    app = build_fastapi_app(pool)
    with TestClient(app) as client:
        pip = client.post(
            "/guests",
            json={"email": "pip@dorm.pt", "first_name": "Pip", "last_name": "Sintra"},
        ).json()
        print(f"guest={pip['email']} full_name={pip['full_name']}")
        # => guest=pip@dorm.pt full_name=Pip Sintra

        b1 = client.post(
            "/bookings",
            json={
                "dormitory_id": lisbon.dormitory_id,
                "primary_guest_id": jumbo.guest_id,
                "reference_code": "LIS-API-01",
                "stay": {"lower": "2026-07-01", "upper": "2026-07-04"},
            },
        ).json()
        b2 = client.post(
            "/bookings",
            json={
                "dormitory_id": lisbon.dormitory_id,
                "primary_guest_id": jumbo.guest_id,
                "reference_code": "LIS-API-02",
                "stay": {"lower": "2026-08-01", "upper": "2026-08-03"},
            },
        ).json()
        patched = client.patch(
            f"/bookings/{b1['booking_id']}",
            json={"stay": {"lower": "2026-07-01", "upper": "2026-07-05"}},
        ).json()
        print(f"patched={patched['reference_code']} upper={patched['stay']['upper']}")
        # => patched=LIS-API-01 upper=2026-07-05

        await pool.execute(
            pgd.insert(RoomAssignment).values(
                RoomAssignment(
                    booking_id=b1["booking_id"],
                    room_id=room.room_id,
                    stay=pgd.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 5)),
                )
            )
        )
        await pool.execute(
            pgd.insert(BookingGuest).values(
                BookingGuest(booking_id=b1["booking_id"], guest_id=pip["guest_id"])
            )
        )
        async with pool.pipeline() as pipe:
            pipe.add(
                pgd.insert(BankTransfer).values(
                    BankTransfer(
                        booking_id=b1["booking_id"],
                        amount=Decimal("420.00"),
                        iban="PT50000201231234567890154",
                    )
                )
            )
            pipe.add(
                pgd.insert(CardPayment).values(
                    CardPayment(
                        booking_id=b1["booking_id"],
                        amount=Decimal("80.00"),
                        card_last4="4242",
                    )
                )
            )

        # Direct Python hydration + model_dump_json() redacts secret=True BankTransfer.iban.
        details = await pool.all(BOOKING_QUERY.into(BookingDetail))
        raw_json = details[0].model_dump_json()
        assert "PT50000201231234567890154" not in raw_json
        assert "<redacted>" in raw_json
        assert len(details[0].payments) == 2
        assert isinstance(details[0].payments[0], BankTransfer)
        assert isinstance(details[0].payments[1], CardPayment)
        assert details[0].payments[0].amount == Decimal("420.00")
        assert details[1].companions == [] and details[1].payments == []
        assert details[1].room is None

        listed = client.get("/bookings").json()
        first, second = listed[0], listed[1]
        assert first["payments"][0]["iban"] == "<redacted>"
        print(
            f"b1={first['booking']['reference_code']} nights={first['nights']} "
            f"dorm={first['dormitory']['code']} room={first['room']['number']} "
            f"lead={first['lead']['first_name']} "
            f"companions={[c['first_name'] for c in first['companions']]}"
        )
        # => b1=LIS-API-01 nights=4 dorm=LIS room=304 lead=Jumbo companions=['Pip']
        print(f"b1_payments={len(first['payments'])} iban={first['payments'][0]['iban']}")
        # => b1_payments=2 iban=<redacted>
        print(
            f"b2={second['booking']['reference_code']} nights={second['nights']} "
            f"room={second['room']} companions={second['companions']} payments={second['payments']}"
        )
        # => b2=LIS-API-02 nights=2 room=None companions=[] payments=[]

        deleted = client.delete(f"/bookings/{b2['booking_id']}").json()
        print(f"deleted={deleted['reference_code']}")
        # => deleted=LIS-API-02

        schemas = client.get("/openapi.json").json()["components"]["schemas"]
        found = sorted(
            s
            for s in schemas
            if s in {"BookingDetail", "BookingReceipt", "BookingDeleted", "GuestPublic"}
        )
        print(f"openapi_schemas={found}")
        # => openapi_schemas=['BookingDeleted', 'BookingDetail', 'BookingReceipt', 'GuestPublic']
```
<!-- /dorm:code -->

---

## Live wire transcript

<!-- dorm:wire cookbook_fastapi_nested_endpoints -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 11 statements in 10 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, email, full_name;
-- → 1 row

-- ── round trip 2 ──
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, reference_code, stay;
-- → 1 row

-- ── round trip 3 ──
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, reference_code, stay;
-- → 1 row

-- ── round trip 4 ──
UPDATE desk.booking
SET
  stay = $1,
  updated_at = now()
WHERE booking_id = $2
RETURNING booking_id, reference_code, stay;
-- → 1 row

-- ── round trip 5 ──
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3);
-- → 1 affected

-- ── round trip 6 ──
INSERT INTO desk.booking_guest (booking_id, guest_id)
VALUES ($1, $2);
-- → 1 affected

-- ── round trip 7 · 2 statements pipelined ──
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, iban)
VALUES ($1, $2, $3, $4);
-- → 1 affected
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, card_last4)
VALUES ($1, $2, $3, $4);
-- → 1 affected

-- ── round trip 8 ──
SELECT booking.booking_id, booking.dormitory_id, booking.primary_guest_id, booking.booking_status_type_id, booking.booking_channel_type_id, booking.stay, booking.reference_code, booking.created_at, booking.updated_at, dormitory.dormitory_id, dormitory.region_id, dormitory.code, dormitory.name, dormitory.city, dormitory.country, dormitory.timezone, dormitory.check_in, dormitory.check_out, dormitory.city_tax, dormitory.opened_on, lead.guest_id, lead.public_id, lead.email, lead.first_name, lead.last_name, lead.full_name, lead.species_type_id, lead.phone, lead.country, lead.birth_date, lead.loyalty_tier_type_id, lead.peanut_points, lead.reinforced_floor, lead.extra_peanuts, lead.mud_bath_access, lead.pillow, lead.marketing_opt_in, lead.created_at, room.room_id, room.dormitory_id, room.number, room.floor, room.room_category_type_id, room.max_weight_kg, room.max_guests, room.amenities, room.out_of_service, _inc_companions.items, _inc_payments.items
FROM desk.booking
JOIN core.dormitory USING (dormitory_id)
JOIN desk.guest AS lead ON booking.primary_guest_id = lead.guest_id
LEFT JOIN desk.room_assignment USING (booking_id)
LEFT JOIN ops.room USING (room_id)
CROSS JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(guest.guest_id, guest.public_id, guest.email, guest.first_name, guest.last_name, guest.full_name, guest.species_type_id, guest.phone, guest.country, guest.birth_date, guest.loyalty_tier_type_id, guest.peanut_points, guest.reinforced_floor, guest.extra_peanuts, guest.mud_bath_access, guest.pillow, guest.marketing_opt_in, guest.created_at) ORDER BY guest.first_name ASC), jsonb_build_array()) AS items
  FROM desk.booking_guest AS booking_guest
  JOIN desk.guest USING (guest_id)
  WHERE booking_guest.booking_id = booking.booking_id
) AS _inc_companions
CROSS JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(payment.payment_id, payment.payment_method_type_id, payment.booking_id, cast(payment.amount AS TEXT), payment.paid_at, payment.card_last4, payment.iban, payment.voucher_code) ORDER BY payment.payment_id ASC), jsonb_build_array()) AS items
  FROM desk.payment AS payment
  WHERE payment.booking_id = booking.booking_id
) AS _inc_payments
ORDER BY booking.reference_code ASC;
-- → 2 rows

-- ── round trip 9 ──
SELECT booking.booking_id, booking.dormitory_id, booking.primary_guest_id, booking.booking_status_type_id, booking.booking_channel_type_id, booking.stay, booking.reference_code, booking.created_at, booking.updated_at, dormitory.dormitory_id, dormitory.region_id, dormitory.code, dormitory.name, dormitory.city, dormitory.country, dormitory.timezone, dormitory.check_in, dormitory.check_out, dormitory.city_tax, dormitory.opened_on, lead.guest_id, lead.public_id, lead.email, lead.first_name, lead.last_name, lead.full_name, lead.species_type_id, lead.phone, lead.country, lead.birth_date, lead.loyalty_tier_type_id, lead.peanut_points, lead.reinforced_floor, lead.extra_peanuts, lead.mud_bath_access, lead.pillow, lead.marketing_opt_in, lead.created_at, room.room_id, room.dormitory_id, room.number, room.floor, room.room_category_type_id, room.max_weight_kg, room.max_guests, room.amenities, room.out_of_service, _inc_companions.items, _inc_payments.items
FROM desk.booking
JOIN core.dormitory USING (dormitory_id)
JOIN desk.guest AS lead ON booking.primary_guest_id = lead.guest_id
LEFT JOIN desk.room_assignment USING (booking_id)
LEFT JOIN ops.room USING (room_id)
CROSS JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(guest.guest_id, guest.public_id, guest.email, guest.first_name, guest.last_name, guest.full_name, guest.species_type_id, guest.phone, guest.country, guest.birth_date, guest.loyalty_tier_type_id, guest.peanut_points, guest.reinforced_floor, guest.extra_peanuts, guest.mud_bath_access, guest.pillow, guest.marketing_opt_in, guest.created_at) ORDER BY guest.first_name ASC), jsonb_build_array()) AS items
  FROM desk.booking_guest AS booking_guest
  JOIN desk.guest USING (guest_id)
  WHERE booking_guest.booking_id = booking.booking_id
) AS _inc_companions
CROSS JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(payment.payment_id, payment.payment_method_type_id, payment.booking_id, cast(payment.amount AS TEXT), payment.paid_at, payment.card_last4, payment.iban, payment.voucher_code) ORDER BY payment.payment_id ASC), jsonb_build_array()) AS items
  FROM desk.payment AS payment
  WHERE payment.booking_id = booking.booking_id
) AS _inc_payments
ORDER BY booking.reference_code ASC;
-- → 2 rows

-- ── round trip 10 ──
DELETE FROM desk.booking
WHERE booking_id = $1
RETURNING booking_id, reference_code;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Probing Complex & Migration SQL](probing_complex_and_migration_sql.md) | [Composite-FK Subtypes →](composite-fk-subtypes.md) |
<!-- /dorm:nav -->

# FastAPI Nested Table Projections & Typed CRUD Endpoints

> [!IMPORTANT]
> **Built-in Pydantic v2 + FastAPI integration**
>
> `pydantic>=2.14.2` ships built into `pgdorm`, while `pgd.Table` stays a lightweight `__slots__` class (zero Pydantic overhead on raw DB reads). Every `pgd.Table`, `pgd.Create[T]`, and `pgd.Patch[T]` implements Pydantic v2's `__get_pydantic_core_schema__`, and `.into(BaseModel)` honors `validation_alias`, `AliasChoices`, and `by_name=True` out of the box:
>
> ```bash
> uv add pgdorm fastapi
> ```

**Problem:** Returning a joined `Booking` together with its `Dormitory`, aliased `lead` and optional `companion` `Guest`s, optional `Room` (joined through a `RoomAssignment` bridge), and polymorphic `Payment` — alongside `POST`, `PATCH`, and `DELETE` endpoints — usually forces you either to maintain sprawling hand-sliced row mappers or to sacrifice static type checking with dynamic model factories.

With `pgdorm`, you write **ordinary, 100% statically-typed `BaseModel` (or `@dataclass` / `NamedTuple`) classes** that embed `pgd.Table` fields directly:

- **Nested `pgd.Table` fields & decorrelated `Select.include(pgd.include(...))` inside `.into(Model)`**: `BookingDetail` declares `booking: Booking`, `dormitory: Dormitory`, `lead: Guest`, `room: Room | None`, plus 1:N `payments: list[Payment]` and M:N `companions: list[Guest]` decorrelated via a materialized CTE (`WITH _pgd_inc_base AS MATERIALIZED`) and single-probe `= ANY (ARRAY (...))` `LEFT JOIN` subqueries with native binary `array_agg(...)`. Compose arbitrary multi-level trees (`pgd.include(Dormitory).include(pgd.include(Room, order_by=Room.number.asc(), limit=10).include(pgd.include(RoomAssignment)))`) in **1 RTT** across both binary `record[]` hydration and `JsonMode.SERVER`. `pgdorm` hydrates each table slice and child collection directly from PG v3 binary wire buffers via pre-bound `__slots__` setters and trusted Pydantic DTO construction in **1 RTT**, checks column OIDs once per result, skips intermediate per-row dicts, and omits unused bridge tables (`BookingGuest`, `RoomAssignment`) from `SELECT`.
- **Compile-time join guardrails**: `LEFT`/`RIGHT`/`FULL` joins (and inner joins chained after an outer join) require `T | None`; repeated table joins require `Table.alias(...)`; unjoined table fields fail with `QueryBuildError` before touching PostgreSQL.
- **Narrowed `Returning.into(Model)`**: `pgd.insert(T).values(body).returning(T).into(Receipt)` and `pgd.update(T).patch(body)...returning(T).into(Receipt)` automatically narrow `RETURNING` to the DTO's declared columns (supporting `extra="forbid"`, `@dataclass`, and `NamedTuple` with zero over-fetching).
- **Automatic `secret=True` redaction**: `BankTransfer.iban` (`secret=True`) hydrates polymorphically through `payment: Payment | None` and serializes as `"<redacted>"` in `model_dump_json()` and HTTP JSON responses.

---

## 1. Define statically-typed nested `BaseModel` DTOs and FastAPI routes

<!-- dorm:code cookbook_fastapi_nested_endpoints#build_fastapi_app -->
```python title="examples/cookbook_fastapi_nested_endpoints.py · build_fastapi_app"
def build_fastapi_app(pool: pgd.Pool) -> FastAPI:
    # Mount statically-typed FastAPI routes using pgd.Create[T], pgd.Patch[T], and .into(BaseModel).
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
                    stay=pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 5)),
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

> [!TIP]
> **Request-driven sorting & filtering (`?sort=...`):** Rather than reflecting over model attributes dynamically, map client-supplied field names through an explicit typed allowlist such as `SORT_COLS = {"reference_code": Booking.reference_code, "created_at": Booking.created_at}` and look up `SORT_COLS[sort_key]`. That keeps column expressions strictly typed (zero `Any`), guarantees every sortable column has an index, and prevents requests from ever reaching `secret=True` or internal columns.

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
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT booking.booking_id AS _c0, booking.dormitory_id AS _c1, booking.primary_guest_id AS _c2, booking.booking_status_type_id AS _c3, booking.booking_channel_type_id AS _c4, booking.stay AS _c5, booking.reference_code AS _c6, booking.created_at AS _c7, booking.updated_at AS _c8, dormitory.dormitory_id AS _c9, dormitory.region_id AS _c10, dormitory.code AS _c11, dormitory.name AS _c12, dormitory.city AS _c13, dormitory.country AS _c14, dormitory.timezone AS _c15, dormitory.check_in AS _c16, dormitory.check_out AS _c17, dormitory.city_tax AS _c18, dormitory.opened_on AS _c19, lead.guest_id AS _c20, lead.public_id AS _c21, lead.email AS _c22, lead.first_name AS _c23, lead.last_name AS _c24, lead.full_name AS _c25, lead.species_type_id AS _c26, lead.phone AS _c27, lead.country AS _c28, lead.birth_date AS _c29, lead.loyalty_tier_type_id AS _c30, lead.peanut_points AS _c31, lead.reinforced_floor AS _c32, lead.extra_peanuts AS _c33, lead.mud_bath_access AS _c34, lead.pillow AS _c35, lead.marketing_opt_in AS _c36, lead.created_at AS _c37, room.room_id AS _c38, room.dormitory_id AS _c39, room.number AS _c40, room.floor AS _c41, room.room_category_type_id AS _c42, room.max_weight_kg AS _c43, room.max_guests AS _c44, room.amenities AS _c45, room.out_of_service AS _c46
  FROM desk.booking
  JOIN core.dormitory USING (dormitory_id)
  JOIN desk.guest AS lead ON booking.primary_guest_id = lead.guest_id
  LEFT JOIN desk.room_assignment USING (booking_id)
  LEFT JOIN ops.room USING (room_id)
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
ORDER BY _pgd_inc_base._c6 ASC;
-- → 2 rows

-- ── round trip 9 ──
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT booking.booking_id AS _c0, booking.dormitory_id AS _c1, booking.primary_guest_id AS _c2, booking.booking_status_type_id AS _c3, booking.booking_channel_type_id AS _c4, booking.stay AS _c5, booking.reference_code AS _c6, booking.created_at AS _c7, booking.updated_at AS _c8, dormitory.dormitory_id AS _c9, dormitory.region_id AS _c10, dormitory.code AS _c11, dormitory.name AS _c12, dormitory.city AS _c13, dormitory.country AS _c14, dormitory.timezone AS _c15, dormitory.check_in AS _c16, dormitory.check_out AS _c17, dormitory.city_tax AS _c18, dormitory.opened_on AS _c19, lead.guest_id AS _c20, lead.public_id AS _c21, lead.email AS _c22, lead.first_name AS _c23, lead.last_name AS _c24, lead.full_name AS _c25, lead.species_type_id AS _c26, lead.phone AS _c27, lead.country AS _c28, lead.birth_date AS _c29, lead.loyalty_tier_type_id AS _c30, lead.peanut_points AS _c31, lead.reinforced_floor AS _c32, lead.extra_peanuts AS _c33, lead.mud_bath_access AS _c34, lead.pillow AS _c35, lead.marketing_opt_in AS _c36, lead.created_at AS _c37, room.room_id AS _c38, room.dormitory_id AS _c39, room.number AS _c40, room.floor AS _c41, room.room_category_type_id AS _c42, room.max_weight_kg AS _c43, room.max_guests AS _c44, room.amenities AS _c45, room.out_of_service AS _c46
  FROM desk.booking
  JOIN core.dormitory USING (dormitory_id)
  JOIN desk.guest AS lead ON booking.primary_guest_id = lead.guest_id
  LEFT JOIN desk.room_assignment USING (booking_id)
  LEFT JOIN ops.room USING (room_id)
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
ORDER BY _pgd_inc_base._c6 ASC;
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

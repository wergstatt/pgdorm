from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI, Response
from pydantic import BaseModel, TypeAdapter

import pgdorm as pgd
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    CardPayment,
    Charge,
    Guest,
    Payment,
    PaymentMethod,
    Species,
)


class PatchGuestResponse(BaseModel):
    guest: Guest
    dirty_fields: list[str]
    dirty_mask: int


class PatchDeltaResponse(BaseModel):
    old_points: int
    new_points: int
    full_name: str


def _build_app(db: TestDB) -> FastAPI:
    app = FastAPI(title="pgdorm illustrative API")

    @app.post("/guests")
    async def create_guest(body: pgd.Create[Guest]) -> Guest:
        return await db.one(pgd.insert(Guest).values(body).returning(Guest).tag("web.create_guest"))

    @app.get("/guests/{guest_id}")
    async def get_guest(guest_id: int) -> Guest:
        return await db.one(
            pgd.select(Guest).where(Guest.guest_id == guest_id).tag("web.get_guest")
        )

    @app.get("/guests-raw")
    async def list_guests_raw() -> Response:
        payload = await db.json(
            pgd.select(Guest).order_by(Guest.guest_id.asc()).tag("web.list_guests_json")
        )
        return Response(content=payload, media_type="application/json")

    @app.get("/guests-raw/{guest_id}")
    async def get_guest_raw(guest_id: int) -> Response:
        payload = await db.json_one(
            pgd.select(Guest).where(Guest.guest_id == guest_id).tag("web.get_guest_json")
        )
        return Response(content=payload, media_type="application/json")

    @app.patch("/guests/{guest_id}")
    async def patch_guest(guest_id: int, body: pgd.Patch[Guest]) -> PatchGuestResponse:
        updated = await db.one(
            pgd.update(Guest)
            .patch(body)
            .where(Guest.guest_id == guest_id)
            .returning(Guest)
            .tag("web.patch_guest")
        )
        return PatchGuestResponse(
            guest=updated,
            dirty_fields=list(body.dirty_fields()),
            dirty_mask=body.dirty_mask,
        )

    @app.patch("/guests/{guest_id}/delta")
    async def patch_guest_delta(guest_id: int, body: pgd.Patch[Guest]) -> PatchDeltaResponse:
        old_points, new_points, full_name = await db.one(
            pgd.update(Guest)
            .patch(body)
            .where(Guest.guest_id == guest_id)
            .returning(pgd.old(Guest.peanut_points), pgd.new(Guest.peanut_points), Guest.full_name)
            .tag("web.patch_guest_delta")
        )
        return PatchDeltaResponse(
            old_points=old_points,
            new_points=new_points,
            full_name=full_name,
        )

    @app.post("/charges")
    async def create_charge(body: pgd.Create[Charge]) -> Charge:
        return await db.one(
            pgd.insert(Charge).values(body).returning(Charge).tag("web.create_charge")
        )

    return app


async def test_fastapi_pydantic_protocol_end_to_end(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    app = _build_app(dorm_db)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. POST Create[Guest] -> slotted Guest response in 1 RTT
        async with dorm_db.trace() as tr_post:
            resp = await client.post(
                "/guests",
                json={
                    "email": "dumbo@dorm.test",
                    "first_name": "Dumbo",
                    "last_name": "Tusks",
                    "species_type_id": int(Species.FOREST),
                    "peanut_points": 150,
                    "marketing_opt_in": True,
                    "phone": "+49-1234",
                },
            )
        assert resp.status_code == 200, resp.text
        assert tr_post.rtts == 1
        created = resp.json()
        guest_id = created["guest_id"]
        assert created["email"] == "dumbo@dorm.test"
        assert created["species_type_id"] == Species.FOREST
        assert created["peanut_points"] == 150
        assert created["full_name"] == "Dumbo Tusks"
        assert created["created_at"] is not None

        # 2. Validation rejections on Create: MaxLen, Numeric scale, server_managed/PK
        bad_len = await client.post(
            "/guests",
            json={"email": "len@dorm.test", "first_name": "A", "last_name": "B", "country": "USA"},
        )
        assert bad_len.status_code == 422
        bad_scale = await client.post(
            "/charges",
            json={
                "booking_id": 1,
                "charge_kind_type_id": 1,
                "description": "Mud bath",
                "unit_price": "10.123",
            },
        )
        assert bad_scale.status_code == 422
        bad_extra = await client.post(
            "/guests",
            json={
                "guest_id": 999,
                "email": "extra@dorm.test",
                "first_name": "A",
                "last_name": "B",
            },
        )
        assert bad_extra.status_code == 422
        bad_server_col = await client.post(
            "/guests",
            json={
                "email": "srv@dorm.test",
                "first_name": "A",
                "last_name": "B",
                "created_at": datetime(2026, 6, 1, tzinfo=UTC).isoformat(),
            },
        )
        assert bad_server_col.status_code == 422

        # 3. PATCH 3-state semantics: explicit falsy (0, False, "") kept; omitted untouched
        async with dorm_db.trace() as tr_patch:
            resp_falsy = await client.patch(
                f"/guests/{guest_id}",
                json={
                    "first_name": "Babar",
                    "peanut_points": 0,
                    "marketing_opt_in": False,
                    "phone": "",
                },
            )
        assert resp_falsy.status_code == 200, resp_falsy.text
        assert tr_patch.rtts == 1
        body_falsy = resp_falsy.json()
        assert body_falsy["dirty_fields"] == [
            "first_name",
            "phone",
            "peanut_points",
            "marketing_opt_in",
        ]
        assert body_falsy["guest"]["email"] == "dumbo@dorm.test"
        assert body_falsy["guest"]["peanut_points"] == 0
        assert body_falsy["guest"]["marketing_opt_in"] is False
        assert body_falsy["guest"]["phone"] == ""
        assert body_falsy["guest"]["full_name"] == "Babar Tusks"

        # 3b. PG 18 RETURNING OLD/NEW delta via Patch[Guest] in 1 RTT
        async with dorm_db.trace() as tr_delta:
            resp_delta = await client.patch(
                f"/guests/{guest_id}/delta",
                json={"peanut_points": 200},
            )
        assert resp_delta.status_code == 200, resp_delta.text
        assert tr_delta.rtts == 1
        delta_json = resp_delta.json()
        assert delta_json["old_points"] == 0
        assert delta_json["new_points"] == 200
        assert delta_json["full_name"] == "Babar Tusks"

        # 4. PATCH explicit null clears nullable `phone`, while null on NOT NULL `first_name` -> 422
        resp_null_ok = await client.patch(f"/guests/{guest_id}", json={"phone": None})
        assert resp_null_ok.status_code == 200, resp_null_ok.text
        assert resp_null_ok.json()["dirty_fields"] == ["phone"]
        assert resp_null_ok.json()["guest"]["phone"] is None

        resp_null_err = await client.patch(f"/guests/{guest_id}", json={"first_name": None})
        assert resp_null_err.status_code == 422

        resp_ro_err = await client.patch(
            f"/guests/{guest_id}",
            json={"created_at": datetime(2026, 6, 1, tzinfo=UTC).isoformat()},
        )
        assert resp_ro_err.status_code == 422

        # 5. GET returns slotted Guest serialized directly via __get_pydantic_core_schema__
        async with dorm_db.trace() as tr_get:
            resp_get = await client.get(f"/guests/{guest_id}")
        assert resp_get.status_code == 200
        assert tr_get.rtts == 1
        assert resp_get.json()["phone"] is None

        # 5b. Zero-hydration Rust JSON endpoints (`db.json` & `db.json_one`) match Pydantic JSON
        async with dorm_db.trace() as tr_raw:
            resp_raw_list = await client.get("/guests-raw")
            resp_raw_one = await client.get(f"/guests-raw/{guest_id}")
        assert resp_raw_list.status_code == 200
        assert resp_raw_one.status_code == 200
        assert tr_raw.rtts == 2
        assert resp_raw_list.json() == [resp_raw_one.json()]
        raw_guest = TypeAdapter(Guest).validate_json(resp_raw_one.content)
        assert raw_guest.guest_id == guest_id
        assert raw_guest.email == "dumbo@dorm.test"
        assert raw_guest.peanut_points == 200
        assert raw_guest.full_name == "Babar Tusks"

    with pytest.raises(LookupError, match="Expected exactly 1 row"):
        await dorm_db.json_one(pgd.select(Guest).where(Guest.guest_id == -1))

    # 6. Zero Pydantic overhead on DB hydration: slotted pg.Table, never BaseModel, no __dict__
    hydrated = await dorm_db.one(pgd.select(Guest).where(Guest.guest_id == guest_id))
    assert not isinstance(hydrated, BaseModel)
    assert not hasattr(hydrated, "__dict__")

    # Direct TypeAdapter(Guest) JSON round-trip preserves slotted pg.Table
    guest_adapter: TypeAdapter[Guest] = TypeAdapter(Guest)
    roundtripped = guest_adapter.validate_json(guest_adapter.dump_json(hydrated))
    assert roundtripped == hydrated
    assert not hasattr(roundtripped, "__dict__")

    # 7. OpenAPI schema assertions (clean titles, excluded read-only cols, MaxLen, 3-state Patch)
    openapi = app.openapi()
    schemas = openapi["components"]["schemas"]
    assert "Guest" in schemas
    assert "GuestCreate" in schemas
    assert "GuestPatch" in schemas

    create_props = schemas["GuestCreate"]["properties"]
    assert "guest_id" not in create_props
    assert "created_at" not in create_props
    assert "full_name" not in create_props
    assert create_props["country"]["anyOf"][0]["maxLength"] == 2
    assert set(schemas["GuestCreate"]["required"]) == {"email", "first_name", "last_name"}

    patch_schema = schemas["GuestPatch"]
    patch_props = patch_schema["properties"]
    assert "required" not in patch_schema
    assert "guest_id" not in patch_props
    assert "created_at" not in patch_props
    assert "full_name" not in patch_props
    assert patch_props["country"]["anyOf"][0]["maxLength"] == 2
    # Nullable `phone` allows null in OpenAPI, non-nullable `first_name` does not
    assert any(opt.get("type") == "null" for opt in patch_props["phone"]["anyOf"])
    assert patch_props["first_name"].get("type") == "string"


def test_pure_python_patch_and_create_dto_invariants() -> None:
    # Fluent Col[V]-typed Patch builder (works with zero Pydantic installed)
    p0 = pgd.Patch(Guest)
    assert not p0
    assert p0.dirty_mask == 0
    assert p0.get(Guest.peanut_points) is pgd.UNSET

    p1 = p0.set(Guest.phone, None).set(Guest.peanut_points, 0).set(Guest.first_name, "Ada")
    assert bool(p1)
    assert not p0  # immutable-style builder
    assert p1.dirty_fields() == ("first_name", "phone", "peanut_points")  # canonical ordinal order
    assert p1.get(Guest.first_name) == "Ada"
    assert p1.get(Guest.peanut_points) == 0
    assert p1.get(Guest.phone) is None
    assert p1.get(Guest.email) is pgd.UNSET
    assert p1.dirty_mask == (
        (1 << Guest.__pg_column_order__.index("first_name"))
        | (1 << Guest.__pg_column_order__.index("phone"))
        | (1 << Guest.__pg_column_order__.index("peanut_points"))
    )

    # Guardrails: empty patch, read-only columns, NOT NULL -> None
    with pytest.raises(ValueError, match="empty Patch"):
        pgd.update(Guest).patch(p0)

    with pytest.raises(ValueError, match="read-only"):
        p0.set(Guest.guest_id, 1)

    with pytest.raises(ValueError, match="read-only"):
        p0.set(Guest.created_at, datetime.now(UTC))

    with pytest.raises(TypeError, match="NOT NULL"):
        pgd.Patch(Guest, first_name=None)

    # Create[T] excludes identity, generated, and server_managed columns
    c = pgd.Create(Guest, email="local@dorm.test", first_name="Ada", last_name="Tusk")
    model = c.to_model()
    assert isinstance(model, Guest)
    assert model.email == "local@dorm.test"
    assert [getattr(model, name) for name in ("guest_id", "created_at")] == [None, None]
    assert c.target is Guest
    assert c.to_dict()["email"] == "local@dorm.test"
    assert c.email == "local@dorm.test"
    assert c.phone is pgd.UNSET
    assert "Create[Guest]" in repr(c)
    assert c == pgd.Create(Guest, email="local@dorm.test", first_name="Ada", last_name="Tusk")
    assert c != "not-a-create"

    assert p1.first_name == "Ada"
    assert p1.email is pgd.UNSET
    assert "Patch[Guest]" in repr(p1)
    assert p1 == pgd.Patch(Guest, first_name="Ada", peanut_points=0, phone=None)
    assert p1 != "not-a-patch"
    assert p1.set(Guest.email, pgd.UNSET) is p1

    # Pydantic dump round-trip on Create[T] & Patch[T]
    assert TypeAdapter(pgd.Create[Guest]).dump_python(c)["email"] == "local@dorm.test"
    assert TypeAdapter(pgd.Patch[Guest]).dump_python(p1)["peanut_points"] == 0


def test_pydantic_range_sti_and_single_column_table_round_trip() -> None:
    # 1. Range[int] and Booking Range[date] Pydantic JSON/dict round-trip
    int_range_ta = TypeAdapter(pgd.types.Range[int])
    parsed = int_range_ta.validate_json(
        '{"lower": 10, "upper": 20, "lower_inc": true, "upper_inc": false}'
    )
    assert parsed == pgd.types.Range(lower=10, upper=20, lower_inc=True, upper_inc=False)
    dumped = int_range_ta.dump_python(parsed)
    assert dumped == {
        "lower": 10,
        "upper": 20,
        "lower_inc": True,
        "upper_inc": False,
        "empty": False,
    }
    assert int_range_ta.validate_python(parsed) is parsed

    booking_ta = TypeAdapter(Booking)
    b_inst = booking_ta.validate_python(
        {
            "booking_id": 1,
            "dormitory_id": 1,
            "primary_guest_id": 1,
            "stay": {
                "lower": date(2026, 6, 1),
                "upper": date(2026, 6, 5),
                "lower_inc": True,
                "upper_inc": False,
            },
            "reference_code": "BK-1",
            "created_at": datetime(2026, 6, 1, tzinfo=UTC),
            "updated_at": datetime(2026, 6, 1, tzinfo=UTC),
        }
    )
    assert b_inst.stay == pgd.types.Range(
        lower=date(2026, 6, 1), upper=date(2026, 6, 5), lower_inc=True, upper_inc=False
    )

    # 2. Single-column table Pydantic validation & serialization (no 1-col Dormitory table)
    class Solo(pgd.Table, schema="public"):
        solo_id: pgd.Col[int] = pgd.pk()

    solo_ta = TypeAdapter(Solo)
    s_inst = solo_ta.validate_python({"solo_id": 7})
    assert isinstance(s_inst, Solo)
    assert s_inst.solo_id == 7
    assert solo_ta.dump_python(s_inst) == {"solo_id": 7}

    # 3. STI polymorphic Table + Create/Patch discriminator handling in Pydantic
    pay_ta = TypeAdapter(Payment)
    card = pay_ta.validate_python(
        {
            "payment_id": 1,
            "payment_method_type_id": int(PaymentMethod.CARD),
            "booking_id": 1,
            "amount": "50.00",
            "paid_at": datetime(2026, 6, 1, tzinfo=UTC),
            "card_last4": "4242",
        }
    )
    assert isinstance(card, CardPayment)
    assert card.card_last4 == "4242"
    assert pay_ta.dump_python(card)["card_last4"] == "4242"

    # Create[CardPayment] & Patch[CardPayment] exclude the discriminator automatically
    c_card = pgd.Create(CardPayment, booking_id=1, amount=Decimal("10.00"), card_last4="1234")
    assert "payment_method_type_id" not in c_card.to_dict()
    p_card = pgd.Patch(CardPayment, card_last4="9999")
    assert p_card.dirty_fields() == ("card_last4",)
    assert isinstance(
        BankTransfer(booking_id=1, amount=Decimal("20.00"), iban="DE00"), BankTransfer
    )

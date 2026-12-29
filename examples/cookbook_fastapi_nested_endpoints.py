# Cookbook: Statically-typed FastAPI nested Table projections, Returning.into(), & redaction.

import asyncio
from datetime import date
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, computed_field

import pgdorm as pgd
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    BankTransfer,
    Booking,
    BookingChannelType,
    BookingGuest,
    BookingStatusType,
    CardPayment,
    Dormitory,
    Guest,
    Payment,
    PaymentMethodType,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
)

SCHEMA = "ex_cookbook_fastapi_nested_endpoints"

ENDPOINT_TABLES: tuple[pgd.AnyTable, ...] = (
    *ACT1_TABLES,
    BookingStatusType,
    BookingChannelType,
    PaymentMethodType,
    Booking,
    BookingGuest,
    RoomAssignment,
    Payment,
)

# Alias the lead guest so the M:N `companions` include can reference `Guest` cleanly.
LeadGuest = Guest.alias("lead")

# One constant 1-RTT graph combining 1:1 joins with 1:N (`Payment`) and M:N (`Guest` via
# `BookingGuest`) `.include(...)` decorrelated collections without parent row multiplication.
BOOKING_QUERY = (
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
    .order_by(Booking.reference_code.asc())
)


class GuestPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    guest_id: int
    email: str
    full_name: str


class BookingReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    booking_id: int
    reference_code: str
    stay: pgd.types.Range[date]


class BookingDeleted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    booking_id: int
    reference_code: str


class BookingDetail(BaseModel):
    booking: Booking
    dormitory: Dormitory
    lead: Guest
    room: Room | None
    companions: list[Guest]
    payments: list[Payment]

    @computed_field
    @property
    def nights(self) -> int:
        assert self.booking.stay.lower is not None and self.booking.stay.upper is not None
        return (self.booking.stay.upper - self.booking.stay.lower).days


async def setup(pool: pgd.Pool) -> tuple[Dormitory, Room, Guest]:
    # Provision schema tables and seed a Lisbon dormitory, penthouse room, and lead guest.
    await pool.create_all(*ENDPOINT_TABLES)
    iberia = await pool.one(
        pgd.insert(Region).values(Region(code="IBERIA", name="Iberia")).returning(Region)
    )
    lisbon = await pool.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                region_id=iberia.region_id,
                code="LIS",
                name="Lisbon Trunk House",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory)
    )
    room = await pool.one(
        pgd.insert(Room)
        .values(
            Room(
                dormitory_id=lisbon.dormitory_id,
                number="304",
                floor=3,
                room_category_type_id=RoomCategory.PENTHOUSE,
                max_guests=2,
                max_weight_kg=6000,
            )
        )
        .returning(Room)
    )
    jumbo = await pool.one(
        pgd.insert(Guest)
        .values(Guest(email="jumbo@dorm.pt", first_name="Jumbo", last_name="Tagus"))
        .returning(Guest)
    )
    return lisbon, room, jumbo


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


async def run(pool: pgd.Pool, ctx: tuple[Dormitory, Room, Guest]) -> None:
    # Run the FastAPI nested-endpoint lifecycle verification against live PostgreSQL.
    lisbon, room, jumbo = ctx
    await verify_fastapi_lifecycle(pool, lisbon, room, jumbo)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

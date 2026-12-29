"""Live side-by-side PostgreSQL 18 verification for Field Note 1 (UoW & Identity Map)."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import (
    Booking,
    BookingChannel,
    BookingStatus,
    Charge,
    ChargeKind,
    Dormitory,
    Guest,
    LoyaltyTier,
    Species,
)


def _asyncpg_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql://"):
        return "postgresql+asyncpg://" + dsn.removeprefix("postgresql://")
    return dsn


@dataclass(frozen=True, kw_only=True, slots=True)
class ChargeItem:
    charge_kind_type_id: ChargeKind
    description: str
    quantity: int
    unit_price: Decimal


async def _seed_dorm_and_guests(db: TestDB) -> tuple[Dormitory, Guest, Guest]:
    dorm = await db.one(
        pgd.insert(Dormitory)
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
    pip, jumbo = await db.all(
        pgd.insert(Guest)
        .values(
            [
                Guest(email="pip@borneo.org", first_name="Pip", last_name="Kinabatangan"),
                Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Kalahari"),
            ],
        )
        .returning(Guest)
    )
    return dorm, pip, jumbo


@pytest.mark.pg(">=18")
async def test_field_note_uow_pgdorm_invariants(dorm_db: TestDB) -> None:
    dorm, pip, jumbo = await _seed_dorm_and_guests(dorm_db)

    # 1. Detached __slots__ values: mutating in memory never triggers a hidden UPDATE.
    async with dorm_db.trace() as tr_preview, dorm_db.transaction():
        pip.email = "p***@borneo.org"
    assert tr_preview.statement_count == 0

    async with dorm_db.trace() as tr_patch:
        patched = await dorm_db.one(
            pgd.update(Guest)
            .patch(pgd.Patch(Guest, phone="+60 88 555 019"))
            .where(Guest.guest_id == pip.guest_id)
            .returning(Guest)
        )
    assert tr_patch.rtts == 1
    assert patched.email == "pip@borneo.org"
    assert patched.phone == "+60 88 555 019"

    # 2. Value semantics (no Identity Map aliasing) + atomic RETURNING OLD/NEW + generated column.
    g1 = await dorm_db.get(Guest, jumbo.guest_id)
    g2 = await dorm_db.get(Guest, jumbo.guest_id)
    assert g1 == g2
    assert g1 is not g2
    assert not hasattr(g1, "__dict__")

    async with dorm_db.trace() as tr_atomic:
        old_pts, new_pts, full_name = await dorm_db.one(
            pgd.update(Guest)
            .set(
                last_name="Kalahari-Okavango",
                loyalty_tier_type_id=LoyaltyTier.SILVER,
                peanut_points=Guest.peanut_points + 250,
            )
            .where(Guest.guest_id == jumbo.guest_id)
            .returning(
                pgd.old(Guest.peanut_points),
                pgd.new(Guest.peanut_points),
                Guest.full_name,
            )
        )
    assert tr_atomic.rtts == 1
    assert (old_pts, new_pts, full_name) == (0, 250, "Jumbo Kalahari-Okavango")

    # 3. Parent + 3 children fused via currval() in 1 RTT.
    items = [
        ChargeItem(
            charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
            description="Suite",
            quantity=3,
            unit_price=Decimal("180.00"),
        ),
        ChargeItem(
            charge_kind_type_id=ChargeKind.MUD_SPA,
            description="Mud spa",
            quantity=1,
            unit_price=Decimal("45.00"),
        ),
        ChargeItem(
            charge_kind_type_id=ChargeKind.PEANUT_BAR,
            description="Peanuts",
            quantity=2,
            unit_price=Decimal("15.00"),
        ),
    ]
    async with (
        dorm_db.trace() as tr_pipe,
        dorm_db.transaction() as tx,
        tx.pipeline(commit=True) as p,
    ):
        h_b = p.add(
            pgd.insert(Booking)
            .values(
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=jumbo.guest_id,
                    stay=pgd.types.Range(lower=date(2026, 10, 1), upper=date(2026, 10, 4)),
                    reference_code="FN-UOW-001",
                )
            )
            .returning(Booking)
        )
        h_cs = [
            p.add(
                pgd.insert(Charge)
                .values(it, by_name=True, booking_id=pgd.fn.currval(Booking.booking_id))
                .returning(Charge)
            )
            for it in items
        ]
    assert tr_pipe.rtts == 1
    assert h_b.one().reference_code == "FN-UOW-001"
    assert sum((h.one().amount for h in h_cs), Decimal("0.00")) == Decimal("615.00")

    # 4. Set-based upsert preserves excluded loyalty columns in 1 RTT.
    async with dorm_db.trace() as tr_upsert:
        synced = await dorm_db.all(
            pgd.insert(Guest)
            .values(
                [
                    Guest(
                        email="jumbo@savanna.org",
                        first_name="Jumbo",
                        last_name="Kalahari-Okavango",
                        species_type_id=Species.SAVANNA,
                        phone="+267 71 555 001",
                    ),
                    Guest(
                        email="koko@congo.org",
                        first_name="Koko",
                        last_name="Odzala",
                        species_type_id=Species.FOREST,
                        phone=None,
                    ),
                ],
            )
            .on_conflict_do_update(
                Guest.email,
                by_name=True,
                exclude=(Guest.loyalty_tier_type_id, Guest.peanut_points),
            )
            .returning(Guest)
        )
    assert tr_upsert.rtts == 1
    by_email = {r.email: r for r in synced}
    assert by_email["jumbo@savanna.org"].loyalty_tier_type_id is LoyaltyTier.SILVER
    assert by_email["jumbo@savanna.org"].peanut_points == 250
    assert by_email["koko@congo.org"].loyalty_tier_type_id is LoyaltyTier.CALF


@pytest.mark.pg(">=18")
async def test_field_note_uow_sqlalchemy_comparison(
    dorm_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """Empirically verify the SQLAlchemy 2 AsyncSession behaviors contrasted in Field Note 1."""
    sa: Any = pytest.importorskip("sqlalchemy")
    sa_async: Any = pytest.importorskip("sqlalchemy.ext.asyncio")
    sa_orm: Any = pytest.importorskip("sqlalchemy.orm")
    sa_pg: Any = pytest.importorskip("sqlalchemy.dialects.postgresql")
    pytest.importorskip("asyncpg")

    dorm, pip, jumbo = await _seed_dorm_and_guests(dorm_db)

    reg = sa_orm.registry()

    class SaGuest:
        pass

    class SaBooking:
        pass

    class SaCharge:
        pass

    guest_t = sa.Table(
        "guest",
        reg.metadata,
        sa.Column("guest_id", sa.BigInteger, primary_key=True),
        sa.Column("email", sa.Text, nullable=False),
        sa.Column("first_name", sa.Text, nullable=False),
        sa.Column("last_name", sa.Text, nullable=False),
        sa.Column("phone", sa.Text, nullable=True),
        sa.Column("loyalty_tier_type_id", sa.Integer, nullable=False),
        sa.Column("peanut_points", sa.BigInteger, nullable=False, default=0),
        schema="desk",
    )
    booking_t = sa.Table(
        "booking",
        reg.metadata,
        sa.Column("booking_id", sa.BigInteger, primary_key=True),
        sa.Column("dormitory_id", sa.BigInteger, nullable=False),
        sa.Column(
            "primary_guest_id",
            sa.BigInteger,
            sa.ForeignKey("desk.guest.guest_id"),
            nullable=False,
        ),
        sa.Column("booking_status_type_id", sa.Integer, nullable=False),
        sa.Column("booking_channel_type_id", sa.Integer, nullable=False),
        sa.Column("stay", sa_pg.DATERANGE, nullable=False),
        sa.Column("reference_code", sa.Text, nullable=False),
        schema="desk",
    )
    charge_t = sa.Table(
        "charge",
        reg.metadata,
        sa.Column("charge_id", sa.BigInteger, primary_key=True),
        sa.Column(
            "booking_id",
            sa.BigInteger,
            sa.ForeignKey("desk.booking.booking_id"),
            nullable=False,
        ),
        sa.Column("charge_kind_type_id", sa.Integer, nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("quantity", sa.SmallInteger, nullable=False, default=1),
        sa.Column("unit_price", sa.Numeric, nullable=False),
        schema="desk",
    )
    reg.map_imperatively(SaGuest, guest_t)
    reg.map_imperatively(
        SaBooking,
        booking_t,
        properties={"charges": sa_orm.relationship(SaCharge, back_populates="booking")},
    )
    reg.map_imperatively(
        SaCharge,
        charge_t,
        properties={"booking": sa_orm.relationship(SaBooking, back_populates="charges")},
    )

    engine = sa_async.create_async_engine(_asyncpg_dsn(dorm_db.dsn))
    sql_log: list[str] = []

    def _record_sql(
        _conn: Any, _cursor: Any, stmt: str, _params: Any, _ctx: Any, _many: Any
    ) -> None:
        sql_log.append(stmt)

    sa.event.listen(engine.sync_engine, "before_cursor_execute", _record_sql)

    sa_guest: Any = SaGuest
    sa_booking: Any = SaBooking
    sa_charge: Any = SaCharge
    session_factory = sa_async.async_sessionmaker(engine, expire_on_commit=False)
    try:
        # 1. Unit of Work silent write: mutating an attached email persists on commit().
        async with session_factory() as s, s.begin():
            sa_pip = await s.get(sa_guest, pip.guest_id)
            assert sa_pip is not None
            sa_pip.email = "p***@borneo.org"
        reloaded = await dorm_db.get(Guest, pip.guest_id)
        assert reloaded is not None
        assert reloaded.email == "p***@borneo.org"

        # 2. Identity Map aliasing (a is b) + stale cached points after server-side UPDATE.
        async with session_factory() as s, s.begin():
            a = await s.get(sa_guest, jumbo.guest_id)
            b = await s.scalar(sa.select(sa_guest).where(sa_guest.guest_id == jumbo.guest_id))
            assert a is not None
            assert a is b
            assert hasattr(a, "_sa_instance_state")
            await s.execute(
                sa.update(sa_guest)
                .where(sa_guest.guest_id == jumbo.guest_id)
                .values(peanut_points=sa_guest.peanut_points + 250)
                .execution_options(synchronize_session=False)
            )
            assert a.peanut_points == 0  # Identity Map holds stale 0 until refresh/expire!
            await s.refresh(a)
            assert a.peanut_points == 250

        # 3. UoW graph flush: parent INSERT RETURNING must round-trip before child INSERTs.
        sql_log.clear()
        async with session_factory() as s, s.begin():
            bk = sa_booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=jumbo.guest_id,
                booking_status_type_id=int(BookingStatus.CONFIRMED),
                booking_channel_type_id=int(BookingChannel.DIRECT),
                stay=sa_pg.Range(date(2026, 10, 1), date(2026, 10, 4)),
                reference_code="SA-UOW-001",
                charges=[
                    sa_charge(
                        charge_kind_type_id=int(ChargeKind.NIGHTLY_RATE),
                        description="Suite",
                        quantity=3,
                        unit_price=Decimal("180.00"),
                    ),
                    sa_charge(
                        charge_kind_type_id=int(ChargeKind.MUD_SPA),
                        description="Mud spa",
                        quantity=1,
                        unit_price=Decimal("45.00"),
                    ),
                    sa_charge(
                        charge_kind_type_id=int(ChargeKind.PEANUT_BAR),
                        description="Peanuts",
                        quantity=2,
                        unit_price=Decimal("15.00"),
                    ),
                ],
            )
            s.add(bk)
        insert_stmts = [q for q in sql_log if q.lstrip().upper().startswith("INSERT")]
        assert len(insert_stmts) >= 2
    finally:
        await engine.dispose()

"""Live side-by-side PostgreSQL 18 verification for Field Note 1 (UoW & Identity Map)."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pg
from pgdorm import Col
from pgdorm.testing import PgContainerInfo, TestDB


def _asyncpg_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql://"):
        return "postgresql+asyncpg://" + dsn.removeprefix("postgresql://")
    return dsn


class FnGuest(pg.Table):
    fn_guest_id: Col[int] = pg.pk(default=pg.identity())
    email: Col[str] = pg.col(unique=True)
    first_name: Col[str] = pg.col()
    last_name: Col[str] = pg.col()
    full_name: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
    phone: Col[str | None] = pg.col(default=None)
    loyalty_level: Col[int] = pg.col(default=1)
    peanut_points: Col[int] = pg.col(default=0)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)


class FnBooking(pg.Table):
    fn_booking_id: Col[int] = pg.pk(default=pg.identity())
    fn_guest_id: Col[int] = pg.fk(FnGuest.fn_guest_id, on_delete=pg.enums.OnDelete.CASCADE)
    reference_code: Col[str] = pg.col(unique=True)
    check_in_on: Col[date] = pg.col()


class FnCharge(pg.Table):
    fn_charge_id: Col[int] = pg.pk(default=pg.identity())
    fn_booking_id: Col[int] = pg.fk(FnBooking.fn_booking_id, on_delete=pg.enums.OnDelete.CASCADE)
    description: Col[str] = pg.col()
    quantity: Col[pg.Int2] = pg.col(default=1)
    unit_price: Col[Decimal] = pg.col()
    amount: Col[Decimal] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.amount, cls.quantity * cls.unit_price),)


@dataclass(frozen=True, kw_only=True, slots=True)
class ChargeItem:
    description: str
    quantity: int
    unit_price: Decimal


@pytest.mark.pg("==18")
async def test_field_note_uow_pgdorm_invariants(pg_db: TestDB) -> None:
    await pg_db.create_all(FnGuest, FnBooking, FnCharge)
    pip, jumbo = await pg_db.all(
        pg.insert_many(
            FnGuest,
            [
                FnGuest(email="pip@borneo.org", first_name="Pip", last_name="Kinabatangan"),
                FnGuest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Kalahari"),
            ],
        ).returning(FnGuest)
    )

    # 1. Detached __slots__ values: mutating in memory never triggers a hidden UPDATE.
    async with pg_db.trace() as tr_preview, pg_db.transaction():
        pip.email = "p***@borneo.org"
    assert tr_preview.statement_count == 0

    async with pg_db.trace() as tr_patch:
        patched = await pg_db.one(
            pg.update(FnGuest)
            .patch(pg.Patch(FnGuest, phone="+60 88 555 019"))
            .where(FnGuest.fn_guest_id == pip.fn_guest_id)
            .returning(FnGuest)
        )
    assert tr_patch.rtts == 1
    assert patched.email == "pip@borneo.org"
    assert patched.phone == "+60 88 555 019"

    # 2. Value semantics (no Identity Map aliasing) + atomic RETURNING OLD/NEW + generated column.
    g1 = await pg_db.get(FnGuest, jumbo.fn_guest_id)
    g2 = await pg_db.get(FnGuest, jumbo.fn_guest_id)
    assert g1 == g2
    assert g1 is not g2
    assert not hasattr(g1, "__dict__")

    async with pg_db.trace() as tr_atomic:
        old_pts, new_pts, full_name = await pg_db.one(
            pg.update(FnGuest)
            .set(
                last_name="Kalahari-Okavango",
                loyalty_level=2,
                peanut_points=FnGuest.peanut_points + 250,
            )
            .where(FnGuest.fn_guest_id == jumbo.fn_guest_id)
            .returning(
                pg.old(FnGuest.peanut_points),
                pg.new(FnGuest.peanut_points),
                FnGuest.full_name,
            )
        )
    assert tr_atomic.rtts == 1
    assert (old_pts, new_pts, full_name) == (0, 250, "Jumbo Kalahari-Okavango")

    # 3. Parent + 3 children fused via currval() in 1 RTT.
    items = [
        ChargeItem(description="Suite", quantity=3, unit_price=Decimal("180.00")),
        ChargeItem(description="Mud spa", quantity=1, unit_price=Decimal("45.00")),
        ChargeItem(description="Peanuts", quantity=2, unit_price=Decimal("15.00")),
    ]
    async with pg_db.trace() as tr_pipe, pg_db.transaction() as tx, tx.pipeline(commit=True) as p:
        h_b = p.add(
            pg.insert(FnBooking)
            .values(
                FnBooking(
                    fn_guest_id=jumbo.fn_guest_id,
                    reference_code="FN-UOW-001",
                    check_in_on=date(2026, 10, 1),
                )
            )
            .returning(FnBooking)
        )
        h_cs = [
            p.add(
                pg.insert(FnCharge)
                .values(it, by_name=True, fn_booking_id=pg.currval(FnBooking.fn_booking_id))
                .returning(FnCharge)
            )
            for it in items
        ]
    assert tr_pipe.rtts == 1
    assert h_b.one().reference_code == "FN-UOW-001"
    assert sum((h.one().amount for h in h_cs), Decimal("0.00")) == Decimal("615.00")

    # 4. Set-based upsert preserves excluded loyalty columns in 1 RTT.
    async with pg_db.trace() as tr_upsert:
        synced = await pg_db.all(
            pg.insert_many(
                FnGuest,
                [
                    FnGuest(
                        email="jumbo@savanna.org",
                        first_name="Jumbo",
                        last_name="Kalahari-Okavango",
                        phone="+267 71 555 001",
                    ),
                    FnGuest(email="koko@congo.org", first_name="Koko", last_name="Odzala"),
                ],
            )
            .on_conflict_do_update(
                FnGuest.email,
                by_name=True,
                exclude=(FnGuest.loyalty_level, FnGuest.peanut_points),
            )
            .returning(FnGuest)
        )
    assert tr_upsert.rtts == 1
    by_email = {r.email: r for r in synced}
    assert by_email["jumbo@savanna.org"].loyalty_level == 2
    assert by_email["jumbo@savanna.org"].peanut_points == 250
    assert by_email["koko@congo.org"].loyalty_level == 1


@pytest.mark.pg("==18")
async def test_field_note_uow_sqlalchemy_comparison(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """Empirically verify the SQLAlchemy 2 AsyncSession behaviors contrasted in Field Note 1."""
    sa: Any = pytest.importorskip("sqlalchemy")
    sa_async: Any = pytest.importorskip("sqlalchemy.ext.asyncio")
    sa_orm: Any = pytest.importorskip("sqlalchemy.orm")
    pytest.importorskip("asyncpg")

    await pg_db.create_all(FnGuest, FnBooking, FnCharge)
    pip, jumbo = await pg_db.all(
        pg.insert_many(
            FnGuest,
            [
                FnGuest(email="pip@borneo.org", first_name="Pip", last_name="Kinabatangan"),
                FnGuest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Kalahari"),
            ],
        ).returning(FnGuest)
    )

    reg = sa_orm.registry()

    class SaGuest:
        pass

    class SaBooking:
        pass

    class SaCharge:
        pass

    guest_t = sa.Table(
        "fn_guest",
        reg.metadata,
        sa.Column("fn_guest_id", sa.BigInteger, primary_key=True),
        sa.Column("email", sa.Text, nullable=False),
        sa.Column("first_name", sa.Text, nullable=False),
        sa.Column("last_name", sa.Text, nullable=False),
        sa.Column("phone", sa.Text, nullable=True),
        sa.Column("loyalty_level", sa.BigInteger, nullable=False, default=1),
        sa.Column("peanut_points", sa.BigInteger, nullable=False, default=0),
    )
    booking_t = sa.Table(
        "fn_booking",
        reg.metadata,
        sa.Column("fn_booking_id", sa.BigInteger, primary_key=True),
        sa.Column(
            "fn_guest_id",
            sa.BigInteger,
            sa.ForeignKey("fn_guest.fn_guest_id", on_delete=pg.enums.OnDelete.NO_ACTION),
            nullable=False,
        ),
        sa.Column("reference_code", sa.Text, nullable=False),
        sa.Column("check_in_on", sa.Date, nullable=False),
    )
    charge_t = sa.Table(
        "fn_charge",
        reg.metadata,
        sa.Column("fn_charge_id", sa.BigInteger, primary_key=True),
        sa.Column(
            "fn_booking_id",
            sa.BigInteger,
            sa.ForeignKey("fn_booking.fn_booking_id", on_delete=pg.enums.OnDelete.NO_ACTION),
            nullable=False,
        ),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("quantity", sa.SmallInteger, nullable=False, default=1),
        sa.Column("unit_price", sa.Numeric, nullable=False),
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

    engine = sa_async.create_async_engine(
        _asyncpg_dsn(pg_info.dsn),
        connect_args={"server_settings": {"search_path": pg_db.schema}},
    )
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
            sa_pip = await s.get(sa_guest, pip.fn_guest_id)
            assert sa_pip is not None
            sa_pip.email = "p***@borneo.org"
        reloaded = await pg_db.get(FnGuest, pip.fn_guest_id)
        assert reloaded is not None
        assert reloaded.email == "p***@borneo.org"

        # 2. Identity Map aliasing (a is b) + stale cached points after server-side UPDATE.
        async with session_factory() as s, s.begin():
            a = await s.get(sa_guest, jumbo.fn_guest_id)
            b = await s.scalar(sa.select(sa_guest).where(sa_guest.fn_guest_id == jumbo.fn_guest_id))
            assert a is not None
            assert a is b
            assert hasattr(a, "_sa_instance_state")
            await s.execute(
                sa.update(sa_guest)
                .where(sa_guest.fn_guest_id == jumbo.fn_guest_id)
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
                fn_guest_id=jumbo.fn_guest_id,
                reference_code="SA-UOW-001",
                check_in_on=date(2026, 10, 1),
                charges=[
                    sa_charge(description="Suite", quantity=3, unit_price=Decimal("180.00")),
                    sa_charge(description="Mud spa", quantity=1, unit_price=Decimal("45.00")),
                    sa_charge(description="Peanuts", quantity=2, unit_price=Decimal("15.00")),
                ],
            )
            s.add(bk)
        insert_stmts = [q for q in sql_log if q.lstrip().upper().startswith("INSERT")]
        assert len(insert_stmts) >= 2
    finally:
        await engine.dispose()

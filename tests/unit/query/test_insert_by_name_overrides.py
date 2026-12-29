from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pgd
from tests.test_support.dorm import (
    CardPayment,
    CleaningTask,
    Guest,
    Species,
    StageGuestFeed,
)
from tests.unit.query.test_insert_by_name import BnOptionalOnly, DuckBaseModel, GuestDto


def test_insert_values_by_name_all_sources_and_overrides() -> None:
    # 1. @dataclass + nullable default=UNSET omitted + LowerEmail TypeDecorator bound
    c_dc = pgd.compile(
        pgd.insert(Guest).values(
            GuestDto(email="  A1@HERD.ORG ", first_name="Alpha", last_name="Herd"), by_name=True
        )
    )
    assert "INSERT INTO desk.guest (" in c_dc.sql
    assert "public_id" not in c_dc.sql
    assert "full_name" not in c_dc.sql
    c_opt = pgd.compile(pgd.insert(BnOptionalOnly).values({}, by_name=True))
    assert "DEFAULT VALUES" in c_opt.sql

    # 2. Duck-typed Pydantic v2 BaseModel + overrides (currval, param, UNSET)
    c_bm = pgd.compile(
        pgd.insert(Guest).values(
            DuckBaseModel(email="b1@herd.org", first_name="Beta", last_name="Herd"),
            by_name=True,
            peanut_points=pgd.fn.currval(Guest.guest_id),
            phone=pgd.param("phone_p", str),
            pillow=pgd.UNSET,
        )
    )
    assert "currval(pg_get_serial_sequence('desk.guest', 'guest_id'))" in c_bm.sql
    assert "phone" in c_bm.sql

    # 3. Mapping + exclude + override replacing source field
    c_map = pgd.compile(
        pgd.insert(Guest).values(
            {"email": "c1@herd.org", "first_name": "Old", "last_name": "Herd", "scratch": "drop"},
            by_name=True,
            exclude=("scratch",),
            first_name="Gamma",
        )
    )
    assert "INSERT INTO desk.guest (" in c_map.sql
    assert "scratch" not in c_map.sql

    # 4. Create (same-table and cross-table)
    c_create_same = pgd.compile(
        pgd.insert(Guest).values(
            pgd.Create(Guest, email="d1@herd.org", first_name="Delta", last_name="Herd"),
            by_name=True,
        )
    )
    assert "email, first_name, last_name" in c_create_same.sql

    c_create_cross = pgd.compile(
        pgd.insert(Guest).values(
            pgd.Create(
                StageGuestFeed,
                email="e1@herd.org",
                first_name="Eps",
                last_name="Herd",
                species_type_id=Species.SAVANNA,
                country="PT",
            ),
            by_name=True,
            exclude=(StageGuestFeed.country,),
        )
    )
    assert "INSERT INTO desk.guest (" in c_create_cross.sql

    # 5. Table sources: same-table hydrated (skips identity & server_managed) & cross-table
    hydrated = Guest(
        guest_id=99,
        email="f1@herd.org",
        first_name="Fox",
        last_name="Herd",
        phone=None,
    )
    hydrated.created_at = datetime(2026, 1, 1, tzinfo=UTC)
    c_same_tbl = pgd.compile(pgd.insert(Guest).values(hydrated, by_name=True))
    assert "guest_id" not in c_same_tbl.sql
    assert "created_at" not in c_same_tbl.sql

    c_cross_tbl = pgd.compile(
        pgd.insert(Guest).values(
            StageGuestFeed(
                email="g1@herd.org",
                first_name="Golf",
                last_name="Herd",
                species_type_id=Species.SAVANNA,
                peanut_points=4,
            ),
            by_name=True,
            exclude=("country",),
        )
    )
    assert "email, first_name, last_name" in c_cross_tbl.sql

    # 6. STI variant and disjoint CTI subtype auto-inject discriminator
    @dataclass(frozen=True, kw_only=True, slots=True)
    class StiDto:
        booking_id: int
        amount: Decimal
        card_last4: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class CtiDto:
        room_id: int
        summary: str

    assert (
        "payment_method_type_id"
        in pgd.compile(
            pgd.insert(CardPayment).values(
                StiDto(booking_id=1, amount=Decimal("5.00"), card_last4="4242"), by_name=True
            )
        ).sql
    )
    assert (
        "task_kind_type_id"
        in pgd.compile(
            pgd.insert(CleaningTask).values(CtiDto(room_id=1, summary="towels"), by_name=True)
        ).sql
    )


def test_on_conflict_do_update_by_name_both_orders_and_partial_payloads() -> None:
    # 1. Insert.values(Table).on_conflict_do_update(..., by_name=True, exclude=...) skips uuidv7()
    q1 = pgd.compile(
        pgd.insert(Guest)
        .values(Guest(email="a@herd.org", first_name="Alpha", last_name="Herd", peanut_points=2))
        .on_conflict_do_update(Guest.email, by_name=True, exclude=(Guest.peanut_points,))
    )
    assert "public_id" not in q1.sql
    assert "guest_id" not in q1.sql
    assert "created_at" not in q1.sql
    assert "full_name" not in q1.sql
    assert "peanut_points = EXCLUDED" not in q1.sql
    assert "first_name = EXCLUDED.first_name" in q1.sql
    assert "last_name = EXCLUDED.last_name" in q1.sql

    # 2. Reversed order: .on_conflict_do_update(..., by_name=True).values(Table) matches exact SQL!
    q2 = pgd.compile(
        pgd.insert(Guest)
        .on_conflict_do_update(Guest.email, by_name=True, exclude=("peanut_points",))
        .values(Guest(email="a@herd.org", first_name="Alpha", last_name="Herd", peanut_points=2))
    )
    assert q2.sql == q1.sql

    # 3. Partial Create & partial DTO payloads NEVER overwrite omitted Python-defaulted cols!
    q_create = pgd.compile(
        pgd.insert(Guest)
        .values(pgd.Create(Guest, email="a@herd.org", first_name="Alpha", last_name="Herd"))
        .on_conflict_do_update(Guest.email, by_name=True)
    )
    upd_part = q_create.sql.split("DO UPDATE SET")[1]
    assert "first_name = EXCLUDED.first_name" in upd_part
    assert "peanut_points" not in upd_part
    assert "preferences" not in upd_part
    assert "public_id" not in upd_part

    q_dto_rev = pgd.compile(
        pgd.insert(Guest)
        .on_conflict_do_update(Guest.email, by_name=True)
        .values(
            DuckBaseModel(email="a@herd.org", first_name="Alpha", last_name="Herd"), by_name=True
        )
    )
    assert "first_name = EXCLUDED.first_name" in q_dto_rev.sql
    assert "last_name = EXCLUDED.last_name" in q_dto_rev.sql

    # 4. InsertMany + by_name=True (both Table rows and DTO rows) + explicit overrides + UNSET
    q_many_tbl = pgd.compile(
        pgd.insert(Guest)
        .values([Guest(email="a@herd.org", first_name="Alpha", last_name="Herd")])
        .on_conflict_do_update(
            Guest.email,
            by_name=True,
            exclude=(Guest.pillow,),
            peanut_points=Guest.peanut_points + 1,
            phone=pgd.UNSET,
            assignments=[Guest.first_name.to(pgd.excluded(Guest.first_name))],
            update_cols=(Guest.first_name,),
        )
    )
    upd_many = q_many_tbl.sql.split("DO UPDATE SET")[1]
    assert "public_id" not in upd_many
    assert "pillow" not in upd_many
    assert "peanut_points = guest.peanut_points + $" in upd_many

    q_many_dto = pgd.compile(
        pgd.insert(Guest)
        .values(
            [DuckBaseModel(email="a@herd.org", first_name="Alpha", last_name="Herd")],
            by_name=True,
        )
        .on_conflict_do_update(Guest.email, by_name=True)
    )
    assert "first_name = EXCLUDED.first_name" in q_many_dto.sql

    # 5. Reversed order fails if 0 sets remain, succeeds if explicit set present
    with pytest.raises(pgd.errors.QueryBuildError, match="matched 0 columns"):
        pgd.insert(BnOptionalOnly).on_conflict_do_update(
            BnOptionalOnly.bn_optional_only_id, by_name=True
        ).values({}, by_name=True)

    q_keep_explicit = pgd.compile(
        pgd.insert(BnOptionalOnly)
        .on_conflict_do_update(BnOptionalOnly.bn_optional_only_id, by_name=True, label="kept")
        .values({}, by_name=True)
    )
    assert "label = $" in q_keep_explicit.sql

    # Empty InsertMany with on_conflict_do_update(by_name=True) builds cleanly
    stmt_empty = (
        pgd.insert(Guest).values([], by_name=True).on_conflict_do_update(Guest.email, by_name=True)
    )
    assert stmt_empty._on_conflict is not None


def test_insert_expr_values_and_insert_many_expr_rejection() -> None:
    # 1. SQL Expr via keyword override (by_name=False and by_name=True)
    row = Guest(email="a@herd.org", first_name="Alpha", last_name="Herd")
    c_ovr = pgd.compile(
        pgd.insert(Guest).values(
            row,
            first_name=pgd.func("upper", pgd.lit("alpha")),
            peanut_points=pgd.lit(10) + pgd.lit(5),
        )
    )
    assert "upper(" in c_ovr.sql
    assert " + " in c_ovr.sql

    c_bn_ovr = pgd.compile(
        pgd.insert(Guest).values(
            GuestDto(email="a@herd.org", first_name="Alpha", last_name="Herd"),
            by_name=True,
            first_name=pgd.func("lower", pgd.lit("ALPHA")),
        )
    )
    assert "lower(" in c_bn_ovr.sql

    # 2. SQL Expr directly on Table(...) attribute (regular table + CTI root column)
    expr_first: Any = pgd.func("trim", pgd.lit("  Alpha  "))
    c_attr = pgd.compile(
        pgd.insert(Guest).values(Guest(email="a@herd.org", first_name=expr_first, last_name="Herd"))
    )
    assert "trim(" in c_attr.sql

    expr_summary: Any = pgd.func("upper", pgd.lit("towels"))
    c_cti = pgd.compile(
        pgd.insert(CleaningTask).values(CleaningTask(room_id=1, summary=expr_summary))
    )
    assert "upper(" in c_cti.sql

    # 3. insert_many rejects SQL Expr on standard & TypeDecorator columns (both by_name modes)
    bad_row = Guest(email="a@herd.org", first_name=expr_first, last_name="Herd")
    with pytest.raises(pgd.errors.QueryBuildError, match=r"pgd\.insert\(\.\.\.\)\.values"):
        pgd.compile(pgd.insert(Guest).values([bad_row]))

    # TypeDecorator column (Guest.email uses LowerEmail) rejects SQL Expr before _bind_value.
    bad_dec_row = Guest(email=expr_first, first_name="A", last_name="Herd")
    with pytest.raises(pgd.errors.QueryBuildError, match=r"pgd\.insert\(\.\.\.\)\.values"):
        pgd.compile(pgd.insert(Guest).values([bad_dec_row]))

    with pytest.raises(pgd.errors.QueryBuildError, match=r"pipe\.stage\(\.\.\.\) \+ pgd\.merge"):
        pgd.compile(
            pgd.insert(Guest).values(
                [{"email": "a@herd.org", "first_name": expr_first, "last_name": "Herd"}],
                by_name=True,
            )
        )


def test_by_name_namedtuple_and_preserve_removal() -> None:
    from typing import NamedTuple

    class GuestTuple(NamedTuple):
        email: str
        first_name: str
        last_name: str

    row = GuestTuple(email="nt@herd.org", first_name="Nala", last_name="Herd")
    q_single = pgd.compile(pgd.insert(Guest).values(row, by_name=True))
    assert "INSERT INTO desk.guest" in q_single.sql
    q_many = pgd.compile(pgd.insert(Guest).values([row], by_name=True))
    assert "unnest(" in q_many.sql

    with pytest.raises(pgd.errors.QueryBuildError, match="unsupported source type: tuple"):
        pgd.insert(Guest).values([("a@b.c", "A", "B")], by_name=True)

    with pytest.raises(pgd.errors.QueryBuildError, match="preserve"):
        pgd.insert(Guest).values(
            Guest(email="a@herd.org", first_name="Alpha", last_name="Herd")
        ).on_conflict_do_update(Guest.email, preserve=(Guest.first_name,))

    # Create[T] preserves client-supplied public_id(server_managed=False) on insert_many
    from uuid import UUID

    from tests.test_support.external_fk_fixtures import ExternalOrder

    client_uid = UUID("01960000-0000-7000-8000-000000000042")
    create_order = pgd.Create(
        ExternalOrder,
        order_uuid=client_uid,
        region_id=1,
        auth_user_id=2,
        legacy_customer_id=3,
        unique_auth_user_id=4,
        uq_auth_user_id=5,
        partial_auth_user_id=6,
        created_code="ORD-1",
    )
    q_create_uid = pgd.compile(pgd.insert(ExternalOrder).values([create_order]))
    assert "order_uuid" in q_create_uid.sql
    assert any(isinstance(p, list) and client_uid in p for p in q_create_uid.params)

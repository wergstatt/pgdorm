from dataclasses import dataclass
from typing import assert_type

import pgdorm as pg
from tests.test_support.dorm import Guest, Payment, Room


@dataclass(frozen=True, slots=True)
class GuestCard:
    guest_id: int
    first_name: str


def check_positive_type_reveals(
    pool: pg.Pool,
    read_pool: pg.ReadPool,
    tx: pg.Transaction,
    rtx: pg.ReadTransaction,
) -> None:
    _ = (pool, read_pool, tx, rtx)

    # Entity select, typed tuple projection, and `.into(...)` row model
    q_all = pg.select(Guest)
    assert_type(q_all, pg.Select[Guest])

    q_cols = pg.select(Guest).columns(Guest.guest_id, Guest.first_name)
    assert_type(q_cols, pg.Select[tuple[int, str]])

    q_card = pg.select(Guest).into(GuestCard)
    assert_type(q_card, pg.Select[GuestCard])

    # Expressions, named params, and type-checked Col.to(...)
    pred = Guest.guest_id == 1
    assert_type(pred, pg.Expr[bool])

    p_gid = pg.param("gid", int)
    assert_type(p_gid, pg.ParamRef[int])

    # PEP 747 TypeForm: unions and generics preserve exact ParamRef[T] static types
    p_opt = pg.param("maybe_id", int | None)
    assert_type(p_opt, pg.ParamRef[int | None])

    p_tags = pg.param("tags", list[str])
    assert_type(p_tags, pg.ParamRef[list[str]])

    assign = Guest.first_name.to("Kofi")
    assert_type(assign, pg.Assign)

    # SetOps and CTEs
    q_union = pg.union(q_all, q_all)
    assert_type(q_union, pg.SetOp[Guest])

    c = pg.cte("active_guests", q_all)
    q_with = pg.with_(c, query=q_all)
    assert_type(q_with, pg.WithQuery[Guest])

    # Prepared queries preserve read/write distinction
    pq_read = pg.prepare(pg.select(Guest).where(Guest.guest_id == p_gid))
    assert_type(pq_read, pg.ReadPreparedQuery[Guest])
    assert_type(pq_read.bind(1), pg.ReadBoundQuery[Guest])

    pq_write = pg.prepare(pg.delete(Guest).where(Guest.guest_id == p_gid))
    assert_type(pq_write, pg.PreparedQuery[Guest])
    assert_type(pq_write.bind(1), pg.BoundQuery[Guest])

    # DML RETURNING overloads & PG 18 OLD/NEW
    g_row = Guest(first_name="Kofi", last_name="Mensah", email="k@dorm.io")
    ins_row = pg.insert(Guest).values(g_row).returning(Guest)
    assert_type(ins_row, pg.Returning[Guest])

    ins_cols = pg.insert(Guest).values(g_row).returning(Guest.guest_id, Guest.first_name)
    assert_type(ins_cols, pg.Returning[tuple[int, str]])

    upd_diff = (
        pg.update(Guest)
        .set(Guest.first_name.to("Kofi II"))
        .where(Guest.guest_id == 1)
        .returning(pg.old(Guest.first_name), pg.new(Guest.first_name))
    )
    assert_type(upd_diff, pg.Returning[tuple[str, str]])

    # Create / Patch DTOs
    c_dto = pg.Create(Guest, first_name="Kofi", last_name="Mensah", email="k@dorm.io")
    assert_type(c_dto, pg.Create[Guest])

    p_dto = pg.Patch(Guest).set(Guest.first_name, "Kofi III")
    assert_type(p_dto, pg.Patch[Guest])

    assert_type(pg.select(Room), pg.Select[Room])
    assert_type(pg.select(Payment), pg.Select[Payment])

    @dataclass(frozen=True, slots=True)
    class _NestedPaymentCard:
        payment_id: int
        guest: GuestCard

    q_nested = pg.select(Payment).join(Guest).into(_NestedPaymentCard)
    assert_type(q_nested, pg.Select[_NestedPaymentCard])


def test_typing_reveal_matrix_compiles_cleanly() -> None:
    q = pg.select(Guest).into(GuestCard)
    assert "guest_id" in pg.compile(q).sql

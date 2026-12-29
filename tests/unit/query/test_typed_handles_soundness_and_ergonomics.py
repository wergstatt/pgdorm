"""Unit tests for typed CTE/LATERAL handles, ORDER BY/search_path, soundness, and ergonomics."""

from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.model import NamedExpr
from pgdorm.query import CycleClause, SearchClause
from tests.test_support.dorm import (
    Booking,
    Charge,
    FrontDeskNote,
    Guest,
    Region,
    Room,
    StageGuestFeed,
)

pytestmark = pytest.mark.unit


def test_order_by_qualifier_preservation_for_cte_lateral_alias_and_setop() -> None:
    cnt = pgd.fn.count().alias("cnt")
    by_guest = pgd.cte(
        "by_guest",
        pgd.select(Booking)
        .columns(Booking.primary_guest_id, cnt)
        .group_by(Booking.primary_guest_id),
    )
    q_cte = pgd.compile(
        pgd.select(Guest)
        .join_cte(by_guest, Guest.guest_id, by_guest[Booking.primary_guest_id])
        .columns(Guest.first_name, by_guest[cnt])
        .order_by(by_guest[cnt].desc())
    )
    assert "ORDER BY by_guest.cnt DESC" in q_cte.sql

    top_charge = pgd.lateral(
        pgd.select(Charge)
        .columns(Charge.amount)
        .where(Charge.booking_id == Booking.booking_id)
        .order_by(Charge.amount.desc())
        .limit(1),
        alias="top_c",
    )
    q_lat = pgd.compile(
        pgd.select(Booking)
        .join_lateral(top_charge)
        .columns(Booking.booking_id, top_charge[Charge.amount])
        .order_by(top_charge[Charge.amount].desc())
    )
    assert "ORDER BY top_c.amount DESC" in q_lat.sql

    # Aliased expression emits unqualified alias in ORDER BY
    doubled = (Guest.peanut_points * 2).alias("dbl")
    q_alias = pgd.compile(
        pgd.select(Guest).columns(Guest.guest_id, doubled).order_by(doubled.asc())
    )
    assert "ORDER BY dbl ASC" in q_alias.sql

    # SetOp ORDER BY stays unqualified
    q_union = pgd.compile(
        pgd.union_all(
            pgd.select(Region).columns(Region.name),
            pgd.select(Region).columns(Region.name),
        ).order_by(Region.name.desc())
    )
    assert q_union.sql.endswith("ORDER BY name DESC")


def test_subquery_search_path_propagation_across_select_and_dml() -> None:
    # Verify search_path propagates through every subquery combinator (exists, not_exists,
    # subquery, in_subquery, not_in_subquery) and compound expression wrapper.
    sub_b = (
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .where(Booking.primary_guest_id == Guest.guest_id)
    )
    sub_cnt = (
        pgd.select(Booking)
        .columns(pgd.fn.count())
        .where(Booking.primary_guest_id == Guest.guest_id)
    )
    sub_ids = pgd.select(Booking).columns(Booking.primary_guest_id)

    ex = pgd.exists(sub_b)
    nex = pgd.not_exists(sub_b)
    sq = pgd.subquery(sub_cnt)
    insq = pgd.in_subquery(Guest.guest_id, sub_ids)
    ninsq = pgd.not_in_subquery(Guest.guest_id, sub_ids)
    nested_in = pgd.in_subquery(sq, pgd.select(Booking).columns(Booking.booking_id))

    # Compound wrappers: binary, unary, between, in_any, cast, coalesce, case, alias
    compound_where = (
        ex
        & (~nex)
        & insq
        & ninsq
        & nested_in
        & sq.is_not_null()
        & (~sq.is_null())
        & ((sq + 1) > 0)
        & sq.between(0, 100)
        & sq.in_any([1, 2])
        & (sq.cast(str) != "")
        & (pgd.cast(sq, str) != "x")
        & (pgd.fn.coalesce(sq, 0) >= 0)
        & (pgd.case((ex, 1), else_=0) == 1)
    )
    sel_q = (
        pgd.select(Guest)
        .join(Booking, on=(Guest.guest_id == Booking.primary_guest_id) & ex)
        .columns(Guest.guest_id, sq.alias("booking_cnt"))
        .where(compound_where)
        .group_by(Guest.guest_id)
        .having(pgd.exists(sub_b))
    )
    sql_none = pgd.compile(sel_q, search_path=None).sql
    sql_sp = pgd.compile(sel_q, search_path="tenant_a").sql
    assert sql_none == sql_sp  # explicit schemas preserved identically

    # DML statements also invoke _rust_for_search_path with non-None search_path
    upd_q = pgd.update(Guest).set(peanut_points=pgd.fn.coalesce(sq, 0)).where(ex)
    assert "UPDATE desk.guest" in pgd.compile(upd_q, search_path="tenant_a").sql
    del_q = pgd.delete(Guest).where(nex)
    assert "DELETE FROM desk.guest" in pgd.compile(del_q, search_path="tenant_a").sql
    ins_q = (
        pgd.insert(Guest)
        .values(
            Guest(email="s@dorm.pt", first_name="S", last_name="P"),
            peanut_points=pgd.fn.coalesce(sq, 0),
        )
        .on_conflict_do_update(Guest.email, peanut_points=pgd.fn.coalesce(sq, 0), where=ex)
    )
    assert "INSERT INTO desk.guest" in pgd.compile(ins_q, search_path="tenant_a").sql
    mrg_q = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(Guest.peanut_points.to(pgd.fn.coalesce(sq, 0)), where=ex)
    )
    assert "MERGE INTO desk.guest" in pgd.compile(mrg_q, search_path="tenant_a").sql


def test_subquery_propagates_search_path_for_unqualified_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Booking, "__pg_schema__", None)
    monkeypatch.setattr(Guest, "__pg_schema__", None)
    sub = pgd.select(Booking).columns(Booking.booking_id)
    q = pgd.select(Guest).where(pgd.exists(sub))
    assert "FROM tenant_x.booking" in pgd.compile(q, search_path="tenant_x").sql
    assert "FROM booking" in pgd.compile(q, search_path=None).sql

    q_proj = pgd.select(Guest).columns(Guest.guest_id, pgd.subquery(sub).alias("first_b"))
    assert "FROM tenant_x.booking" in pgd.compile(q_proj, search_path="tenant_x").sql

    q_upd = pgd.update(Guest).set(peanut_points=1).where(pgd.not_exists(sub))
    assert "FROM tenant_x.booking" in pgd.compile(q_upd, search_path="tenant_x").sql

    q_in = pgd.select(Guest).where(pgd.in_subquery(Guest.guest_id, sub))
    assert "FROM tenant_x.booking" in pgd.compile(q_in, search_path="tenant_x").sql


_Q, _T = pgd.errors.QueryBuildError, TypeError
_SR = pgd.select(Region).columns(Region.region_id)
_SG = pgd.select(Guest).columns(Guest.guest_id)
_AGG = pgd.cte("agg_c", pgd.select(Guest).columns(Guest.guest_id, pgd.fn.count()))
_FAM = pgd.cte(
    "fam", pgd.select(Room).columns(Room.room_id, Room.number, Room.amenities, Room.max_weight_kg)
)
_NUM = pgd.cte("num_c", pgd.select(Charge).columns(Charge.amount, Charge.description))
_PLN = pgd.cte("plain", _SR)
_NOOP = lambda _r: _SR  # noqa: E731
_DEP = pgd.enums.SearchOrder.DEPTH
_R_ID = Region.region_id
_C_M = CycleClause(columns=(Region.name,), set_col="is_cyc", using_col="path")
_C_C = CycleClause(columns=(_R_ID,), set_col="region_id", using_col="path")
_S_RAW: Any = (_DEP, (_R_ID,), "ord_col")
_C_RAW: Any = ((_R_ID,), "is_cyc", "path")


def test_typed_cte_and_lateral_handles_and_recursive_props() -> None:
    ref_id = _AGG[Guest.guest_id]
    assert isinstance(ref_id, NamedExpr)
    assert ref_id.name == "guest_id"
    assert ref_id._pg_type == "int8"
    assert _FAM[Room.room_id]._pg_type == "int8"
    assert _FAM[pgd.lit("a").alias("number")]._pg_type == "varchar(8)"
    assert _FAM[Room.amenities]._pg_type == "text[]"
    assert _NUM[pgd.lit(1.5).alias("amount")]._pg_type == "numeric(10,2)"

    assert "xmin" in pgd.cte("notes", pgd.select(FrontDeskNote))._projected_cols
    assert "id" in pgd.cte("u_cte", pgd.select(pgd.unnest(id=[1, 2])))._projected_cols
    empty_cte = pgd.cte("s_cte", pgd.select_expr(pgd.lit(1).alias("one")))
    assert empty_cte[pgd.lit(1).alias("one")]._pg_type == "int8"
    assert "one" in pgd.cte("wrap_c", pgd.select(empty_cte), columns=("one",))._projected_cols

    d_note = pgd.delete(FrontDeskNote).where(FrontDeskNote.front_desk_note_id == 1)
    d_guest = pgd.delete(Guest).where(Guest.guest_id == 1)
    assert "xmin" in pgd.cte("w_full", d_note.returning(FrontDeskNote))._projected_cols
    w_plain = pgd.cte("w_plain", d_guest.returning(Guest))
    assert "guest_id" in w_plain._projected_cols
    assert "xmin" not in w_plain._projected_cols
    flag = pgd.lit(1).alias("flag")
    assert pgd.cte("w_expr", d_guest.returning(flag))[flag]._pg_type == "int8"
    xm = pgd.xmin(FrontDeskNote)
    assert pgd.cte("w_xmin", d_note.returning(xm))[xm]._pg_type == "xid"

    depth_alias = pgd.lit(0).alias("depth")
    rec = pgd.recursive_cte(
        "tree",
        pgd.select(Region).columns(_R_ID, Region.name, depth_alias),
        lambda r: (
            pgd.select(Region)
            .join_cte(r, Region.parent_region_id, r[_R_ID])
            .columns(_R_ID, Region.name, (r[depth_alias] + 1).alias("depth"))
        ),
        search=SearchClause(order=_DEP, by=(Region.name, depth_alias), set_col="ord_col"),
        cycle=CycleClause(columns=_R_ID, set_col="is_cyc", using_col="cyc_path"),
    )
    assert (rec.search_col.name, rec.cycle_flag.name, rec.cycle_path.name) == (
        "ord_col",
        "is_cyc",
        "cyc_path",
    )
    assert rec.cycle_flag._pg_type == "bool"
    sel_rec = pgd.select(rec).columns(rec[Region.name], rec.cycle_flag, rec.cycle_path)
    assert "ORDER BY ord_col ASC" in pgd.compile(sel_rec.order_by(rec.search_col.asc())).sql


@pytest.mark.parametrize(
    ("match", "fn", "args", "kw"),
    [
        ("non-empty alias", Guest.first_name.alias, ("   ",), {}),
        ("non-empty alias", pgd.fn.count().alias, ("",), {}),
        ("non-empty alias", pgd.subquery(_SG).alias, ("  ",), {}),
        ("non-empty CTE name", pgd.cte, ("  ", pgd.select(Guest)), {}),
        (
            "duplicate column name",
            pgd.cte,
            ("dup", pgd.select(Guest).columns(Guest.guest_id, Guest.guest_id)),
            {},
        ),
        ("declares 2 explicit column", pgd.cte, ("bl", _SG), {"columns": ("a", "b")}),
        ("empty/whitespace column name", pgd.cte, ("be", _SG), {"columns": ("   ",)}),
        (
            "expects Col, aliased Expr",
            SearchClause,
            (),
            {"order": _DEP, "by": ("  ",), "set_col": "o"},
        ),
        ("expects Col, aliased Expr", SearchClause, (), {"order": _DEP, "by": 123, "set_col": "o"}),
        ("at least one column", SearchClause, (), {"order": _DEP, "by": (), "set_col": "o"}),
        (
            "non-empty output column",
            SearchClause,
            (),
            {"order": _DEP, "by": _R_ID, "set_col": "  "},
        ),
        ("non-empty output column", CycleClause, (), {"columns": _R_ID, "set_col": "  "}),
        ("non-empty output column", CycleClause, (), {"columns": _R_ID, "using_col": "  "}),
        ("must differ", CycleClause, (), {"columns": _R_ID, "set_col": "dup", "using_col": "dup"}),
    ],
)
def test_cte_and_clause_builder_errors(match: str, fn: Any, args: Any, kw: Any) -> None:
    with pytest.raises(_Q, match=match):
        fn(*args, **kw)


@pytest.mark.parametrize(
    ("exc", "match", "name", "kw"),
    [
        (_Q, "non-empty CTE name", " ", {}),
        (_T, "SearchClause", "bad_raw_search", {"search": _S_RAW}),
        (_T, "CycleClause", "bad_raw_cycle", {"cycle": _C_RAW}),
        (_Q, "is not projected by base query", "bad_missing", {"cycle": _C_M}),
        (_Q, "collides with an existing projected column", "bad_collide", {"cycle": _C_C}),
    ],
)
def test_recursive_cte_errors(exc: type[Exception], match: str, name: str, kw: Any) -> None:
    with pytest.raises(exc, match=match):
        pgd.recursive_cte(name, _SR, _NOOP, **kw)


@pytest.mark.parametrize(
    ("match", "cte", "key"),
    [
        (r"expects a Col or aliased Expr", _AGG, "guest_id"),
        ("is not projected", _AGG, Guest.email),
        ("incompatible with key type", _AGG, Guest.first_name.alias("guest_id")),
        ("incompatible with key type", _FAM, pgd.lit([1], pg_type=list[int]).alias("amenities")),
        ("incompatible with key type", _NUM, Guest.created_at.alias("description")),
    ],
)
def test_cte_getitem_errors(match: str, cte: Any, key: Any) -> None:
    with pytest.raises(_Q, match=match):
        _ = cte[key]


@pytest.mark.parametrize(
    ("match", "attr"),
    [
        ("has no SEARCH clause", "search_col"),
        ("has no CYCLE clause", "cycle_flag"),
        ("has no CYCLE clause", "cycle_path"),
    ],
)
def test_plain_cte_missing_search_cycle(match: str, attr: str) -> None:
    with pytest.raises(_Q, match=match):
        _ = getattr(_PLN, attr)


def test_lateral_duplicate_column_error() -> None:
    q_dup = pgd.select(Guest).columns(Guest.first_name.alias("x"), Guest.last_name.alias("x"))
    with pytest.raises(_Q, match="duplicate column name"):
        pgd.lateral(q_dup, alias="lat_dup")

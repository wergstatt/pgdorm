"""Unit tests for typed CTE/LATERAL handles, ORDER BY/search_path, soundness, and ergonomics."""

import pytest

import pgdorm as pgd
from pgdorm.model import NamedExpr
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
    cnt = pgd.count().alias("cnt")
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
        pgd.select(Booking).columns(pgd.count()).where(Booking.primary_guest_id == Guest.guest_id)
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
        & (pgd.coalesce(sq, 0) >= 0)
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
    upd_q = pgd.update(Guest).set(peanut_points=pgd.coalesce(sq, 0)).where(ex)
    assert "UPDATE desk.guest" in pgd.compile(upd_q, search_path="tenant_a").sql
    del_q = pgd.delete(Guest).where(nex)
    assert "DELETE FROM desk.guest" in pgd.compile(del_q, search_path="tenant_a").sql
    ins_q = (
        pgd.insert(Guest)
        .values(
            Guest(email="s@dorm.pt", first_name="S", last_name="P"),
            peanut_points=pgd.coalesce(sq, 0),
        )
        .on_conflict_do_update(Guest.email, peanut_points=pgd.coalesce(sq, 0), where=ex)
    )
    assert "INSERT INTO desk.guest" in pgd.compile(ins_q, search_path="tenant_a").sql
    mrg_q = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(Guest.peanut_points.to(pgd.coalesce(sq, 0)), where=ex)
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


def test_typed_cte_and_lateral_handles_validation_and_recursive_props() -> None:
    # Empty alias rejected on Expr, Col, and _SubqueryCarrierExpr
    with pytest.raises(pgd.QueryBuildError, match="non-empty alias"):
        Guest.first_name.alias("   ")
    with pytest.raises(pgd.QueryBuildError, match="non-empty alias"):
        pgd.count().alias("")
    with pytest.raises(pgd.QueryBuildError, match="non-empty alias"):
        pgd.subquery(pgd.select(Guest).columns(Guest.guest_id)).alias("  ")

    # Empty CTE name rejected
    with pytest.raises(pgd.QueryBuildError, match="non-empty CTE name"):
        pgd.cte("  ", pgd.select(Guest))
    with pytest.raises(pgd.QueryBuildError, match="non-empty CTE name"):
        pgd.recursive_cte(
            " ",
            pgd.select(Region).columns(Region.region_id),
            lambda _r: pgd.select(Region).columns(Region.region_id),
        )

    # Duplicate output names rejected at CTE and LATERAL build time
    with pytest.raises(pgd.QueryBuildError, match="duplicate column name"):
        pgd.cte("dup_cols", pgd.select(Guest).columns(Guest.guest_id, Guest.guest_id))
    with pytest.raises(pgd.QueryBuildError, match="duplicate column name"):
        pgd.lateral(
            pgd.select(Guest).columns(Guest.first_name.alias("x"), Guest.last_name.alias("x")),
            alias="lat_dup",
        )

    # Explicit columns= length mismatch and empty name rejected
    with pytest.raises(pgd.QueryBuildError, match="declares 2 explicit column"):
        pgd.cte("bad_len", pgd.select(Guest).columns(Guest.guest_id), columns=("a", "b"))
    with pytest.raises(pgd.QueryBuildError, match="empty/whitespace column name"):
        pgd.cte("bad_empty", pgd.select(Guest).columns(Guest.guest_id), columns=("   ",))

    # Unaliased expressions inside CTE are skipped cleanly while named columns remain accessible
    agg_cte = pgd.cte("agg_c", pgd.select(Guest).columns(Guest.guest_id, pgd.count()))
    ref_id = agg_cte[Guest.guest_id]
    assert isinstance(ref_id, NamedExpr)
    assert ref_id.name == "guest_id"
    assert ref_id._pg_type == "int8"

    # Non-Col/NamedExpr key, missing column, and pg_type family mismatch rejected
    with pytest.raises(pgd.QueryBuildError, match=r"expects a Col or aliased Expr"):
        _ = agg_cte["guest_id"]  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.QueryBuildError, match="is not projected"):
        _ = agg_cte[Guest.email]
    with pytest.raises(pgd.QueryBuildError, match="incompatible with key type"):
        _ = agg_cte[Guest.first_name.alias("guest_id")]

    # Compatible pg_type families: int4/int8, varchar/text, numeric/float8, arrays, custom
    fam_cte = pgd.cte(
        "fam",
        pgd.select(Room).columns(
            Room.room_id,
            Room.number,
            Room.amenities,
            Charge.amount if False else Room.max_weight_kg,
        ),
    )
    assert fam_cte[Room.room_id]._pg_type == "int8"
    assert fam_cte[pgd.lit("a").alias("number")]._pg_type == "varchar(8)"
    assert fam_cte[Room.amenities]._pg_type == "text[]"
    with pytest.raises(pgd.QueryBuildError, match="incompatible with key type"):
        _ = fam_cte[pgd.lit([1]).alias("amenities")]

    num_cte = pgd.cte("num_c", pgd.select(Charge).columns(Charge.amount, Charge.description))
    assert num_cte[pgd.lit(1.5).alias("amount")]._pg_type == "numeric(10,2)"
    with pytest.raises(pgd.QueryBuildError, match="incompatible with key type"):
        _ = num_cte[Guest.created_at.alias("description")]

    # AllTableCols on optimistic_lock=True table (FrontDeskNote), UnnestSource, and WriteCte
    note_cte = pgd.cte("notes", pgd.select(FrontDeskNote))
    assert "xmin" in note_cte._projected_cols
    u_cte = pgd.cte("u_cte", pgd.select(pgd.unnest(id=[1, 2])))
    assert "id" in u_cte._projected_cols
    empty_cte = pgd.cte("s_cte", pgd.select_expr(pgd.lit(1).alias("one")))
    assert empty_cte[pgd.lit(1).alias("one")]._pg_type == "int8"
    # CteSource with AllTableCols
    cte_of_cte = pgd.cte("wrap_c", pgd.select(empty_cte), columns=("one",))
    assert "one" in cte_of_cte._projected_cols

    # WriteCte returning Table (with & without optimistic_lock) and returning expr/xmin
    w_full = pgd.cte(
        "w_full",
        pgd.delete(FrontDeskNote)
        .where(FrontDeskNote.front_desk_note_id == 1)
        .returning(FrontDeskNote),
    )
    assert "xmin" in w_full._projected_cols
    w_plain = pgd.cte(
        "w_plain",
        pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest),
    )
    assert "guest_id" in w_plain._projected_cols
    assert "xmin" not in w_plain._projected_cols
    w_expr = pgd.cte(
        "w_expr",
        pgd.delete(Guest).where(Guest.guest_id == 1).returning(pgd.lit(1).alias("flag")),
    )
    assert w_expr[pgd.lit(1).alias("flag")]._pg_type == "int8"
    w_xmin = pgd.cte(
        "w_xmin",
        pgd.delete(FrontDeskNote)
        .where(FrontDeskNote.front_desk_note_id == 1)
        .returning(pgd.xmin(FrontDeskNote)),
    )
    assert w_xmin[pgd.xmin(FrontDeskNote)]._pg_type == "xid"

    from pgdorm.query import CycleClause, SearchClause

    # Recursive CTE search/cycle properties & validation
    depth_alias = pgd.lit(0).alias("depth")
    rec = pgd.recursive_cte(
        "tree",
        pgd.select(Region).columns(Region.region_id, Region.name, depth_alias),
        lambda r: (
            pgd.select(Region)
            .join_cte(r, Region.parent_region_id, r[Region.region_id])
            .columns(Region.region_id, Region.name, (r[depth_alias] + 1).alias("depth"))
        ),
        search=SearchClause(
            order=pgd.enums.SearchOrder.DEPTH,
            by=(Region.name, depth_alias),
            set_col="ord_col",
        ),
        cycle=CycleClause(columns=Region.region_id, set_col="is_cyc", using_col="cyc_path"),
    )
    assert rec.search_col.name == "ord_col"
    assert rec.cycle_flag.name == "is_cyc"
    assert rec.cycle_flag._pg_type == "bool"
    assert rec.cycle_path.name == "cyc_path"
    assert (
        "ORDER BY ord_col ASC"
        in pgd.compile(
            pgd.select(rec)
            .columns(rec[Region.name], rec.cycle_flag, rec.cycle_path)
            .order_by(rec.search_col.asc())
        ).sql
    )

    plain_cte = pgd.cte("plain", pgd.select(Region).columns(Region.region_id))
    with pytest.raises(pgd.QueryBuildError, match="has no SEARCH clause"):
        _ = plain_cte.search_col
    with pytest.raises(pgd.QueryBuildError, match="has no CYCLE clause"):
        _ = plain_cte.cycle_flag
    with pytest.raises(pgd.QueryBuildError, match="has no CYCLE clause"):
        _ = plain_cte.cycle_path

    # Invalid SearchClause / CycleClause keys, empty/duplicate output names, and raw tuple rejection
    with pytest.raises(pgd.QueryBuildError, match="expects Col, aliased Expr"):
        SearchClause(order=pgd.enums.SearchOrder.DEPTH, by=("  ",), set_col="ord_col")
    with pytest.raises(pgd.QueryBuildError, match="expects Col, aliased Expr"):
        SearchClause(
            order=pgd.enums.SearchOrder.DEPTH,
            by=123,  # ty: ignore[invalid-argument-type]
            set_col="ord_col",
        )
    with pytest.raises(pgd.QueryBuildError, match="at least one column"):
        SearchClause(order=pgd.enums.SearchOrder.DEPTH, by=(), set_col="ord_col")
    with pytest.raises(pgd.QueryBuildError, match="non-empty output column"):
        SearchClause(order=pgd.enums.SearchOrder.DEPTH, by=Region.region_id, set_col="  ")
    with pytest.raises(pgd.QueryBuildError, match="non-empty output column"):
        CycleClause(columns=Region.region_id, set_col="  ")
    with pytest.raises(pgd.QueryBuildError, match="non-empty output column"):
        CycleClause(columns=Region.region_id, using_col="  ")
    with pytest.raises(pgd.QueryBuildError, match="must differ"):
        CycleClause(columns=Region.region_id, set_col="dup", using_col="dup")
    with pytest.raises(TypeError, match="SearchClause"):
        pgd.recursive_cte(
            "bad_raw_search",
            pgd.select(Region).columns(Region.region_id),
            lambda _r: pgd.select(Region).columns(Region.region_id),
            search=(pgd.enums.SearchOrder.DEPTH, (Region.region_id,), "ord_col"),  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(TypeError, match="CycleClause"):
        pgd.recursive_cte(
            "bad_raw_cycle",
            pgd.select(Region).columns(Region.region_id),
            lambda _r: pgd.select(Region).columns(Region.region_id),
            cycle=((Region.region_id,), "is_cyc", "path"),  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(pgd.QueryBuildError, match="is not projected by base query"):
        pgd.recursive_cte(
            "bad_missing",
            pgd.select(Region).columns(Region.region_id),
            lambda _r: pgd.select(Region).columns(Region.region_id),
            cycle=CycleClause(columns=(Region.name,), set_col="is_cyc", using_col="path"),
        )
    with pytest.raises(pgd.QueryBuildError, match="collides with an existing projected column"):
        pgd.recursive_cte(
            "bad_collide",
            pgd.select(Region).columns(Region.region_id),
            lambda _r: pgd.select(Region).columns(Region.region_id),
            cycle=CycleClause(columns=(Region.region_id,), set_col="region_id", using_col="path"),
        )

"""Unit tests for typed CTE/LATERAL handles, ORDER BY/search_path, soundness, and ergonomics."""

import pytest

import pgdorm as pg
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
    cnt = pg.count().alias("cnt")
    by_guest = pg.cte(
        "by_guest",
        pg.select(Booking)
        .columns(Booking.primary_guest_id, cnt)
        .group_by(Booking.primary_guest_id),
    )
    q_cte = pg.compile(
        pg.select(Guest)
        .join_cte(by_guest, Guest.guest_id, by_guest[Booking.primary_guest_id])
        .columns(Guest.first_name, by_guest[cnt])
        .order_by(by_guest[cnt].desc())
    )
    assert "ORDER BY by_guest.cnt DESC" in q_cte.sql

    top_charge = pg.lateral(
        pg.select(Charge)
        .columns(Charge.amount)
        .where(Charge.booking_id == Booking.booking_id)
        .order_by(Charge.amount.desc())
        .limit(1),
        alias="top_c",
    )
    q_lat = pg.compile(
        pg.select(Booking)
        .join_lateral(top_charge)
        .columns(Booking.booking_id, top_charge[Charge.amount])
        .order_by(top_charge[Charge.amount].desc())
    )
    assert "ORDER BY top_c.amount DESC" in q_lat.sql

    # Aliased expression emits unqualified alias in ORDER BY
    doubled = (Guest.peanut_points * 2).alias("dbl")
    q_alias = pg.compile(pg.select(Guest).columns(Guest.guest_id, doubled).order_by(doubled.asc()))
    assert "ORDER BY dbl ASC" in q_alias.sql

    # SetOp ORDER BY stays unqualified
    q_union = pg.compile(
        pg.union_all(
            pg.select(Region).columns(Region.name),
            pg.select(Region).columns(Region.name),
        ).order_by(Region.name.desc())
    )
    assert q_union.sql.endswith("ORDER BY name DESC")


def test_subquery_search_path_propagation_across_select_and_dml() -> None:
    # Verify search_path propagates through every subquery combinator (exists, not_exists,
    # subquery, in_subquery, not_in_subquery) and compound expression wrapper.
    sub_b = (
        pg.select(Booking)
        .columns(Booking.booking_id)
        .where(Booking.primary_guest_id == Guest.guest_id)
    )
    sub_cnt = (
        pg.select(Booking).columns(pg.count()).where(Booking.primary_guest_id == Guest.guest_id)
    )
    sub_ids = pg.select(Booking).columns(Booking.primary_guest_id)

    ex = pg.exists(sub_b)
    nex = pg.not_exists(sub_b)
    sq = pg.subquery(sub_cnt)
    insq = pg.in_subquery(Guest.guest_id, sub_ids)
    ninsq = pg.not_in_subquery(Guest.guest_id, sub_ids)
    nested_in = pg.in_subquery(sq, pg.select(Booking).columns(Booking.booking_id))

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
        & (pg.cast(sq, str) != "x")
        & (pg.coalesce(sq, 0) >= 0)
        & (pg.case((ex, 1), else_=0) == 1)
    )
    sel_q = (
        pg.select(Guest)
        .join(Booking, on=(Guest.guest_id == Booking.primary_guest_id) & ex)
        .columns(Guest.guest_id, sq.alias("booking_cnt"))
        .where(compound_where)
        .group_by(Guest.guest_id)
        .having(pg.exists(sub_b))
    )
    sql_none = pg.compile(sel_q, search_path=None).sql
    sql_sp = pg.compile(sel_q, search_path="tenant_a").sql
    assert sql_none == sql_sp  # explicit schemas preserved identically

    # DML statements also invoke _rust_for_search_path with non-None search_path
    upd_q = pg.update(Guest).set(peanut_points=pg.coalesce(sq, 0)).where(ex)
    assert "UPDATE desk.guest" in pg.compile(upd_q, search_path="tenant_a").sql
    del_q = pg.delete(Guest).where(nex)
    assert "DELETE FROM desk.guest" in pg.compile(del_q, search_path="tenant_a").sql
    ins_q = (
        pg.insert(Guest)
        .values(
            Guest(email="s@dorm.pt", first_name="S", last_name="P"),
            peanut_points=pg.coalesce(sq, 0),
        )
        .on_conflict_do_update(Guest.email, peanut_points=pg.coalesce(sq, 0), where=ex)
    )
    assert "INSERT INTO desk.guest" in pg.compile(ins_q, search_path="tenant_a").sql
    mrg_q = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(Guest.peanut_points.to(pg.coalesce(sq, 0)), where=ex)
    )
    assert "MERGE INTO desk.guest" in pg.compile(mrg_q, search_path="tenant_a").sql


def test_subquery_propagates_search_path_for_unqualified_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Booking, "__pg_schema__", None)
    monkeypatch.setattr(Guest, "__pg_schema__", None)
    sub = pg.select(Booking).columns(Booking.booking_id)
    q = pg.select(Guest).where(pg.exists(sub))
    assert "FROM tenant_x.booking" in pg.compile(q, search_path="tenant_x").sql
    assert "FROM booking" in pg.compile(q, search_path=None).sql

    q_proj = pg.select(Guest).columns(Guest.guest_id, pg.subquery(sub).alias("first_b"))
    assert "FROM tenant_x.booking" in pg.compile(q_proj, search_path="tenant_x").sql

    q_upd = pg.update(Guest).set(peanut_points=1).where(pg.not_exists(sub))
    assert "FROM tenant_x.booking" in pg.compile(q_upd, search_path="tenant_x").sql

    q_in = pg.select(Guest).where(pg.in_subquery(Guest.guest_id, sub))
    assert "FROM tenant_x.booking" in pg.compile(q_in, search_path="tenant_x").sql


def test_typed_cte_and_lateral_handles_validation_and_recursive_props() -> None:
    # Empty alias rejected on Expr, Col, and _SubqueryCarrierExpr
    with pytest.raises(pg.QueryBuildError, match="non-empty alias"):
        Guest.first_name.alias("   ")
    with pytest.raises(pg.QueryBuildError, match="non-empty alias"):
        pg.count().alias("")
    with pytest.raises(pg.QueryBuildError, match="non-empty alias"):
        pg.subquery(pg.select(Guest).columns(Guest.guest_id)).alias("  ")

    # Empty CTE name rejected
    with pytest.raises(pg.QueryBuildError, match="non-empty CTE name"):
        pg.cte("  ", pg.select(Guest))
    with pytest.raises(pg.QueryBuildError, match="non-empty CTE name"):
        pg.recursive_cte(
            " ",
            pg.select(Region).columns(Region.region_id),
            lambda _r: pg.select(Region).columns(Region.region_id),
        )

    # Duplicate output names rejected at CTE and LATERAL build time
    with pytest.raises(pg.QueryBuildError, match="duplicate column name"):
        pg.cte("dup_cols", pg.select(Guest).columns(Guest.guest_id, Guest.guest_id))
    with pytest.raises(pg.QueryBuildError, match="duplicate column name"):
        pg.lateral(
            pg.select(Guest).columns(Guest.first_name.alias("x"), Guest.last_name.alias("x")),
            alias="lat_dup",
        )

    # Explicit columns= length mismatch and empty name rejected
    with pytest.raises(pg.QueryBuildError, match="declares 2 explicit column"):
        pg.cte("bad_len", pg.select(Guest).columns(Guest.guest_id), columns=("a", "b"))
    with pytest.raises(pg.QueryBuildError, match="empty/whitespace column name"):
        pg.cte("bad_empty", pg.select(Guest).columns(Guest.guest_id), columns=("   ",))

    # Unaliased expressions inside CTE are skipped cleanly while named columns remain accessible
    agg_cte = pg.cte("agg_c", pg.select(Guest).columns(Guest.guest_id, pg.count()))
    ref_id = agg_cte[Guest.guest_id]
    assert isinstance(ref_id, NamedExpr)
    assert ref_id.name == "guest_id"
    assert ref_id._pg_type == "int8"

    # Non-Col/NamedExpr key, missing column, and pg_type family mismatch rejected
    with pytest.raises(pg.QueryBuildError, match=r"expects a Col or aliased Expr"):
        _ = agg_cte["guest_id"]  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.QueryBuildError, match="is not projected"):
        _ = agg_cte[Guest.email]
    with pytest.raises(pg.QueryBuildError, match="incompatible with key type"):
        _ = agg_cte[Guest.first_name.alias("guest_id")]

    # Compatible pg_type families: int4/int8, varchar/text, numeric/float8, arrays, custom
    fam_cte = pg.cte(
        "fam",
        pg.select(Room).columns(
            Room.room_id,
            Room.number,
            Room.amenities,
            Charge.amount if False else Room.max_weight_kg,
        ),
    )
    assert fam_cte[Room.room_id]._pg_type == "int8"
    assert fam_cte[pg.lit("a").alias("number")]._pg_type == "varchar(8)"
    assert fam_cte[Room.amenities]._pg_type == "text[]"
    with pytest.raises(pg.QueryBuildError, match="incompatible with key type"):
        _ = fam_cte[pg.lit([1]).alias("amenities")]

    num_cte = pg.cte("num_c", pg.select(Charge).columns(Charge.amount, Charge.description))
    assert num_cte[pg.lit(1.5).alias("amount")]._pg_type == "numeric(10,2)"
    with pytest.raises(pg.QueryBuildError, match="incompatible with key type"):
        _ = num_cte[Guest.created_at.alias("description")]

    # AllTableCols on optimistic_lock=True table (FrontDeskNote), UnnestSource, and WriteCte
    note_cte = pg.cte("notes", pg.select(FrontDeskNote))
    assert "xmin" in note_cte._projected_cols
    u_cte = pg.cte("u_cte", pg.select(pg.unnest(id=[1, 2])))
    assert "id" in u_cte._projected_cols
    empty_cte = pg.cte("s_cte", pg.select_expr(pg.lit(1).alias("one")))
    assert empty_cte[pg.lit(1).alias("one")]._pg_type == "int8"
    # CteSource with AllTableCols
    cte_of_cte = pg.cte("wrap_c", pg.select(empty_cte), columns=("one",))
    assert "one" in cte_of_cte._projected_cols

    # WriteCte returning Table (with & without optimistic_lock) and returning expr/xmin
    w_full = pg.cte(
        "w_full",
        pg.delete(FrontDeskNote)
        .where(FrontDeskNote.front_desk_note_id == 1)
        .returning(FrontDeskNote),
    )
    assert "xmin" in w_full._projected_cols
    w_plain = pg.cte(
        "w_plain",
        pg.delete(Guest).where(Guest.guest_id == 1).returning(Guest),
    )
    assert "guest_id" in w_plain._projected_cols
    assert "xmin" not in w_plain._projected_cols
    w_expr = pg.cte(
        "w_expr",
        pg.delete(Guest).where(Guest.guest_id == 1).returning(pg.lit(1).alias("flag")),
    )
    assert w_expr[pg.lit(1).alias("flag")]._pg_type == "int8"
    w_xmin = pg.cte(
        "w_xmin",
        pg.delete(FrontDeskNote)
        .where(FrontDeskNote.front_desk_note_id == 1)
        .returning(pg.xmin(FrontDeskNote)),
    )
    assert w_xmin[pg.xmin(FrontDeskNote)]._pg_type == "xid"

    from pgdorm.query import CycleClause, SearchClause

    # Recursive CTE search/cycle properties & validation
    depth_alias = pg.lit(0).alias("depth")
    rec = pg.recursive_cte(
        "tree",
        pg.select(Region).columns(Region.region_id, Region.name, depth_alias),
        lambda r: (
            pg.select(Region)
            .join_cte(r, Region.parent_region_id, r[Region.region_id])
            .columns(Region.region_id, Region.name, (r[depth_alias] + 1).alias("depth"))
        ),
        search=SearchClause(
            order=pg.enums.SearchOrder.DEPTH,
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
        in pg.compile(
            pg.select(rec)
            .columns(rec[Region.name], rec.cycle_flag, rec.cycle_path)
            .order_by(rec.search_col.asc())
        ).sql
    )

    plain_cte = pg.cte("plain", pg.select(Region).columns(Region.region_id))
    with pytest.raises(pg.QueryBuildError, match="has no SEARCH clause"):
        _ = plain_cte.search_col
    with pytest.raises(pg.QueryBuildError, match="has no CYCLE clause"):
        _ = plain_cte.cycle_flag
    with pytest.raises(pg.QueryBuildError, match="has no CYCLE clause"):
        _ = plain_cte.cycle_path

    # Invalid SearchClause / CycleClause keys, empty/duplicate output names, and raw tuple rejection
    with pytest.raises(pg.QueryBuildError, match="expects Col, aliased Expr"):
        SearchClause(order=pg.enums.SearchOrder.DEPTH, by=("  ",), set_col="ord_col")
    with pytest.raises(pg.QueryBuildError, match="expects Col, aliased Expr"):
        SearchClause(
            order=pg.enums.SearchOrder.DEPTH,
            by=123,  # ty: ignore[invalid-argument-type]
            set_col="ord_col",
        )
    with pytest.raises(pg.QueryBuildError, match="at least one column"):
        SearchClause(order=pg.enums.SearchOrder.DEPTH, by=(), set_col="ord_col")
    with pytest.raises(pg.QueryBuildError, match="non-empty output column"):
        SearchClause(order=pg.enums.SearchOrder.DEPTH, by=Region.region_id, set_col="  ")
    with pytest.raises(pg.QueryBuildError, match="non-empty output column"):
        CycleClause(columns=Region.region_id, set_col="  ")
    with pytest.raises(pg.QueryBuildError, match="non-empty output column"):
        CycleClause(columns=Region.region_id, using_col="  ")
    with pytest.raises(pg.QueryBuildError, match="must differ"):
        CycleClause(columns=Region.region_id, set_col="dup", using_col="dup")
    with pytest.raises(TypeError, match="SearchClause"):
        pg.recursive_cte(
            "bad_raw_search",
            pg.select(Region).columns(Region.region_id),
            lambda _r: pg.select(Region).columns(Region.region_id),
            search=(pg.enums.SearchOrder.DEPTH, (Region.region_id,), "ord_col"),  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(TypeError, match="CycleClause"):
        pg.recursive_cte(
            "bad_raw_cycle",
            pg.select(Region).columns(Region.region_id),
            lambda _r: pg.select(Region).columns(Region.region_id),
            cycle=((Region.region_id,), "is_cyc", "path"),  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(pg.QueryBuildError, match="is not projected by base query"):
        pg.recursive_cte(
            "bad_missing",
            pg.select(Region).columns(Region.region_id),
            lambda _r: pg.select(Region).columns(Region.region_id),
            cycle=CycleClause(columns=(Region.name,), set_col="is_cyc", using_col="path"),
        )
    with pytest.raises(pg.QueryBuildError, match="collides with an existing projected column"):
        pg.recursive_cte(
            "bad_collide",
            pg.select(Region).columns(Region.region_id),
            lambda _r: pg.select(Region).columns(Region.region_id),
            cycle=CycleClause(columns=(Region.region_id,), set_col="region_id", using_col="path"),
        )

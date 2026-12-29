"""Edge-case unit tests for SELECT, joins, CTEs, sources, unnest, and `.into(...)` ASTs."""

import importlib
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

import pgdorm as pgd
from pgdorm._compat import frozendict
from pgdorm.enums import JoinKind, LateralJoinKind
from pgdorm.model import ColBase, ColNode, NamedExpr, resolve_pg_type
from tests.test_support.dorm import (
    Booking,
    Dormitory,
    Guest,
    Rate,
    Region,
    Room,
    RoomAssignment,
)


def test_sources_and_unnest_edge_cases() -> None:
    src_mod = importlib.import_module("pgdorm.query._ast._sources")
    unnest_mod = importlib.import_module("pgdorm.query._ast._unnest")

    with pytest.raises(TypeError, match="Expected a Table"):
        src_mod.unwrap_table_cls("bad")
    with pytest.raises(TypeError, match="Unsupported FROM/JOIN source"):
        src_mod.source_alias_name("bad")

    # FuncSource.col: matching def, ord with ordinality, unknown rejection, and undeclared SRF
    fs = src_mod.FuncSource(
        func_expr=pgd.func("generate_series", 1, 2),
        alias_name="gs",
        column_defs=(("a", "int4"), ("b", "text")),
        with_ordinality=True,
    )
    assert fs.col("b")._pg_type == "text"
    assert fs.col("ord")._pg_type == "int8"
    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"Unknown column 'c'.*valid columns: a, b, ord"
    ):
        fs.col("c", int)
    fs_open = src_mod.FuncSource(
        func_expr=pgd.func("generate_series", 1, 2), alias_name="gs", with_ordinality=False
    )
    assert fs_open.col("c", int)._pg_type == "int8"
    assert fs_open.col("d")._pg_type == "text"

    # LateralSource.col: empty name, projected col, unprojected with/without py_type
    lat = pgd.lateral(pgd.select(Room).columns(Room.room_id), alias="lr")
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty column name"):
        lat.col(" ")
    assert lat.col("room_id")._pg_type == "int8"
    assert lat.col("extra", int)._pg_type == "int8"
    assert lat.col("other")._pg_type == "text"

    # _pg_types_compatible array recursion
    assert src_mod._pg_types_compatible("int4[]", "int8[]") is True
    assert src_mod._pg_types_compatible("int4[]", "text[]") is False

    # _CteLookupMixin.col empty name & RecursiveCte missing SEARCH/CYCLE props
    base = pgd.select(Region).columns(Region.region_id, Region.parent_region_id)
    rc = pgd.recursive_cte(
        "reg_tree",
        base,
        lambda ref: (
            pgd.select(Region)
            .join_cte(ref, Region.parent_region_id, "region_id")
            .columns(Region.region_id, Region.parent_region_id)
        ),
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty column name"):
        rc.col("")
    with pytest.raises(pgd.errors.QueryBuildError, match="no CYCLE"):
        _ = rc.cycle_flag
    with pytest.raises(pgd.errors.QueryBuildError, match="no CYCLE"):
        _ = rc.cycle_path
    with pytest.raises(pgd.errors.QueryBuildError, match="no SEARCH"):
        _ = rc.search_col
    empty_cte = pgd.cte("empty_c", pgd.select_from_func(pgd.func("generate_series", 1, 2)))
    assert empty_cte.col("x", int)._pg_type == "int8"
    assert empty_cte.col("y")._pg_type == "text"

    # _unnest.py edge cases
    u_dt = pgd.unnest(
        naive=[datetime(2025, 1, 1)],
        aware=[datetime(2025, 1, 1, tzinfo=UTC)],
        misc=[object()],
    )
    assert u_dt.col_types["naive"] == "timestamp"
    assert u_dt.col_types["aware"] == "timestamptz"
    assert u_dt.col_types["misc"] == "text"
    assert u_dt.col("naive")._pg_type == "timestamp"
    u_empty = unnest_mod.UnnestSource(columns=frozendict(), col_types=frozendict())
    assert u_empty.column_types == ()
    assert u_empty.column_arrays == ()


def test_proj_infer_and_setop_cte_edge_cases() -> None:
    proj_mod = importlib.import_module("pgdorm.query._ast._proj_infer")
    setop_mod = importlib.import_module("pgdorm.query._ast._setop_cte")

    # _proj_infer.py
    ne = NamedExpr(ColNode(table="u", name="x", pg_type="int4"), name="x", pg_type="int4")
    cmap = proj_mod.explicit_col_map([Guest.guest_id, Guest.email.alias("em"), ne, pgd.fn.count()])
    assert cmap["guest_id"] is Guest.guest_id
    assert "em" in cmap
    assert cmap["x"] is None

    with pytest.raises(pgd.errors.QueryBuildError, match="duplicate column name"):
        proj_mod.clean_explicit_cte_names(["a", "a"])

    u_no_ord = pgd.unnest(x=[1, 2], with_ordinality=False)
    assert proj_mod.source_projected_entries(u_no_ord) == [("x", "bigint", None)]

    # _setop_cte.py
    @dataclass(frozen=True)
    class _CteRow:
        x: int

    c = pgd.cte("c1", pgd.select(u_no_ord))
    wq = pgd.with_(c, query=pgd.select(c)).into(_CteRow)
    assert wq.into_target is not None
    assert setop_mod._col_map_for_into(wq) == {}
    assert setop_mod.infer_projected_types(wq) == ("bigint",)

    wwq = pgd.with_(c, query=pgd.delete(Guest).where(Guest.guest_id == 1)).into(_CteRow)
    assert wwq.into_target is not None

    assert setop_mod.infer_projected_types(pgd.delete(Guest).where(Guest.guest_id == 1)) == ()

    s1 = pgd.select(Guest).columns(Guest.guest_id)
    s2 = pgd.select(Guest).columns(Guest.guest_id)
    so = pgd.union(s1, s2)
    with pytest.raises(pgd.errors.QueryBuildError, match="tag"):
        so.tag(" ")
    so2 = (
        so.tag("u_guests")
        .timeout(2.0)
        .allow_seq_scan(reason="ok")
        .allow_unprobeable(reason="ok")
        .offset(5, reason="paging")
    )
    assert so2.op_tag == "u_guests"
    assert so2.timeout_ms == 2000
    assert so2.offset_val == 5
    with pytest.raises(pgd.errors.QueryBuildError, match="limit"):
        so.limit(-1)
    with pytest.raises(pgd.errors.QueryBuildError, match="offset"):
        so.offset(-1)

    with pytest.raises(TypeError, match="cte"):
        pgd.cte("bad", "not_a_query")  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match="ReadQuery"):
        pgd.recursive_cte("r_bad", s1, lambda _ref: "not_a_query")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one CTE"):
        pgd.with_(query=s1)


def test_select_joins_ops_helpers_and_include_edge_cases() -> None:
    # Select basic validation & properties
    with pytest.raises(pgd.errors.QueryBuildError, match="columns"):
        pgd.select(Guest).columns()
    with pytest.raises(pgd.errors.QueryBuildError, match="group_by"):
        pgd.select(Guest).group_by()
    with pytest.raises(pgd.errors.QueryBuildError, match="order_by"):
        pgd.select(Guest).order_by()
    assert pgd.select(Guest)._into is None
    with pytest.raises(pgd.errors.QueryBuildError, match="tag"):
        pgd.select(Guest).tag("")
    assert pgd.select(Guest).allow_unprobeable(reason="ok").unprobeable_ack_reason == "ok"

    # select_expr guards
    with pytest.raises(pgd.errors.QueryBuildError, match="select_expr"):
        pgd.select_expr()
    with pytest.raises(TypeError, match=r"setting\.current"):
        pgd.select_expr(pgd.setting("app.tenant", str))  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match="typed Expr/Col"):
        pgd.select_expr(123)  # ty: ignore[no-matching-overload]

    # _select_joins.py: right_join, full_join, cross_join, join_cte/join_lateral/knn_join guards
    q_right = pgd.select(Dormitory).right_join(Room)
    assert q_right.joins[0].kind is JoinKind.RIGHT
    q_full = pgd.select(Dormitory).full_join(Room)
    assert q_full.joins[0].kind is JoinKind.FULL
    q_cross = pgd.select(Dormitory).cross_join(Region)
    assert q_cross.joins[0].kind is JoinKind.CROSS

    c = pgd.cte("gc", pgd.select(Guest).columns(Guest.guest_id))
    with pytest.raises(TypeError, match="table-less Select"):
        pgd.select_expr(pgd.lit(1)).join_cte(c, Guest.guest_id, "guest_id")

    lat = pgd.lateral(pgd.select(Room).columns(Room.room_id), alias="lr")
    with pytest.raises(TypeError, match="LateralJoinKind"):
        pgd.select(Dormitory).join_lateral(lat, kind="LEFT")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="LateralSource"):
        pgd.select(Dormitory).join_lateral("not_lat")  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match="table-less Select"):
        pgd.select_expr(pgd.lit(1)).knn_join(Rate, on_at=(pgd.lit(1), Rate.rate_id))
    with pytest.raises(TypeError, match="schema Tables"):
        pgd.select(Dormitory).knn_join("bad", on_at=(Dormitory.dormitory_id, Rate.rate_id))  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="LEFT or INNER"):
        pgd.select(Dormitory).knn_join(
            Rate, on_at=(Dormitory.dormitory_id, Rate.rate_id), kind=LateralJoinKind.CROSS
        )

    # _select.py _existing_tables with knn_join
    q_knn = (
        pgd.select(Dormitory)
        .knn_join(Rate, on_at=(Dormitory.dormitory_id, Rate.rate_id))
        .join(Room)
    )
    assert len(q_knn.knn_joins) == 1
    assert len(q_knn.joins) == 1

    # _select_ops.py edge cases
    with pytest.raises(TypeError, match="JoinKind"):
        pgd.select(Dormitory).join(Room, kind="INNER")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="concrete Table"):
        pgd.select(Dormitory).join("not_a_table")  # ty: ignore[invalid-argument-type]
    u = pgd.unnest(x=[1])
    assert pgd.select(Dormitory).cross_join(u).joins[0].kind is JoinKind.CROSS
    with pytest.raises(pgd.errors.QueryBuildError, match="CROSS JOIN"):
        pgd.select(Dormitory).join(u, kind=JoinKind.CROSS, on=Dormitory.dormitory_id == u.col("x"))
    with pytest.raises(TypeError, match="non-table root"):
        pgd.select(u).join(Dormitory)

    # func_select_col branches
    f_sel = pgd.select_from_func(
        pgd.func("generate_series", 1, 2),
        alias="gs",
        columns=[("a", "int4"), ("b", "text")],
        with_ordinality=True,
    )
    assert f_sel.col("b")._pg_type == "text"
    assert f_sel.col("ord")._pg_type == "int8"
    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"Unknown column 'other'.*valid columns: a, b, ord"
    ):
        f_sel.col("other")
    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"Unknown column 'ordinality'.*valid columns: a, b, ord"
    ):
        f_sel.col("ordinality")
    # Default projection includes ord when with_ordinality=True
    assert "SELECT gs.a, gs.b, gs.ord\n" in pgd.compile(f_sel).sql
    f_no_ord = pgd.select_from_func(
        pgd.func("generate_series", 1, 2),
        alias="gs",
        columns=[("a", "int4")],
        with_ordinality=False,
    )
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Unknown column 'ord'.*valid columns: a"):
        f_no_ord.col("ord")
    # Undeclared columns= still permits arbitrary SRF column lookups
    f_open = pgd.select_from_func(
        pgd.func("generate_series", 1, 2), alias="gs", with_ordinality=True
    )
    assert f_open.col("other")._pg_type == "text"
    assert f_open.col("ord")._pg_type == "int8"
    assert "SELECT gs.gs, gs.ord\nFROM generate_series($1, $2) WITH ORDINALITY AS gs(gs, ord)" in (
        pgd.compile(f_open).sql
    )

    # subquery with non-ColBase/non-ExprBase explicit column (ParamRef)
    sq = pgd.subquery(pgd.select_expr(pgd.param("p", int)))
    assert sq._pg_type is None

    with pytest.raises(TypeError, match="not_exists"):
        pgd.not_exists("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="not_in_subquery"):
        pgd.not_in_subquery(Guest.guest_id, "bad")  # ty: ignore[invalid-argument-type]

    # multi_arg_select_error branches: multiple owners & unbound cols (owner is None)
    with pytest.raises(pgd.errors.QueryBuildError, match="single FROM source"):
        pgd.select(Guest.guest_id, Booking.booking_id)  # ty: ignore[invalid-argument-type]
    uc1 = ColBase(name="a", resolved=resolve_pg_type(int), owner=None, spec=pgd.col())  # ty: ignore[invalid-argument-type]
    uc2 = ColBase(name="b", resolved=resolve_pg_type(int), owner=None, spec=pgd.col())  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="single FROM source"):
        pgd.select(uc1, uc2)  # ty: ignore[invalid-argument-type]

    # _select_helpers.py edge cases
    sh_mod = importlib.import_module("pgdorm.query._ast._select_helpers")
    assert (
        sh_mod._extract_plain_order_col_names([pgd.func("lower", Guest.first_name).asc()]) == set()
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="GROUP BY"):
        pgd.select(Room).group_by(pgd.fn.rollup(Room.dormitory_id)).order_by(
            Room.room_id
        ).seek_after(1)
    with pytest.raises(TypeError, match="by= expects"):
        pgd.select(Dormitory).asof_join(
            Rate,
            on_at=(Dormitory.dormitory_id, Rate.rate_id),
            by=123,  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(TypeError, match="2-tuple"):
        pgd.select(Dormitory).asof_join(
            Rate,
            on_at=(Dormitory.dormitory_id, Rate.rate_id),
            by=[(Dormitory.dormitory_id,)],  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(TypeError, match="join_cte"):
        pgd.select(Guest).join_cte(c, on=123)  # ty: ignore[invalid-argument-type]

    # _select_include.py: fallback when parent table 0 has no FK to through, and bad order_by
    q_inc = pgd.select(Dormitory).join(Room).include(pgd.include(Booking, through=RoomAssignment))
    assert len(q_inc.includes) == 1
    with pytest.raises(pgd.errors.QueryBuildError, match="include\\(order_by="):
        pgd.select(Dormitory).include(pgd.include(Room, order_by=123))  # ty: ignore[invalid-argument-type]


def test_joins_into_bindings_and_resolver_edge_cases() -> None:
    joins_mod = importlib.import_module("pgdorm.query._ast._joins")
    ib_mod = importlib.import_module("pgdorm.query._ast._into_bindings")
    ir_mod = importlib.import_module("pgdorm.query._ast._into_resolver")
    sh_mod = importlib.import_module("pgdorm.query._ast._select_helpers")

    # _joins.py: non-concrete source in existing, mismatched via aliases, self-FK unaliased via,
    # and via not matching existing FK
    c = pgd.cte("c_dorm", pgd.select(Dormitory).columns(Dormitory.dormitory_id))
    pair = joins_mod.resolve_fk_join([("c_dorm", c), ("dormitory", Dormitory)], Room)  # ty: ignore[invalid-argument-type]
    assert pair.left_alias == "dormitory"

    r1 = Room.alias("r1")
    r2 = Room.alias("r2")
    with pytest.raises(pgd.errors.JoinLintError, match="single table alias"):
        joins_mod.resolve_fk_join(
            [("dormitory", Dormitory)], r1, via=(r1.dormitory_id, r2.dormitory_id)
        )

    parent_reg = Region.alias("parent_reg")
    self_pair = joins_mod.resolve_fk_join(
        [("region", Region)], parent_reg, via=Region.parent_region_id
    )
    assert self_pair.left_alias == "region"

    with pytest.raises(pgd.errors.JoinLintError, match="No foreign key matching via="):
        joins_mod.resolve_fk_join([("booking", Booking)], Guest, via=Booking.reference_code)
    with pytest.raises(TypeError, match="non-empty sequence of Col"):
        joins_mod.resolve_fk_join([("booking", Booking)], Guest, via=[123])  # ty: ignore[invalid-argument-type]

    # track_uncoalesced_cols skips non-concrete root and join targets (CTE)
    q_cte_join = (
        pgd.select(Dormitory).join_cte(c, Dormitory.dormitory_id, "dormitory_id").join(Room)
    )
    assert isinstance(sh_mod.track_uncoalesced_cols(q_cte_join.source, q_cte_join.joins), set)
    assert isinstance(sh_mod.track_uncoalesced_cols(c, q_cte_join.joins), set)

    # _into_bindings.py edge cases
    assert ib_mod.is_collection_of_model(tuple[int, ...]) == (False, None, False)
    assert ib_mod.is_scalar_col_field("email", int | str, None, ()) is False
    assert ib_mod.is_pure_container_dto(int) is False

    # compute_source_bindings with INNER lateral, asof_join, knn_join
    lat = pgd.lateral(pgd.select(Room).columns(Room.room_id), alias="lr")
    q_multi = (
        pgd.select(Dormitory)
        .join_lateral(lat, kind=LateralJoinKind.INNER)
        .asof_join(Rate, on_at=(Dormitory.dormitory_id, Rate.rate_id))
        .knn_join(Room, on_at=(Dormitory.dormitory_id, Room.room_id))
    )
    bindings, _ = ib_mod.compute_source_bindings(
        q_multi.source, q_multi.joins, q_multi.laterals, q_multi.asof_joins, q_multi.knn_joins
    )
    assert len(bindings) == 3

    # _expr_is_guaranteed_non_null & _expr_references_outer & _node_references_outer
    outer = {"room"}
    assert ib_mod._expr_is_guaranteed_non_null(pgd.fn.count().alias("n"), outer) is True
    assert ib_mod._expr_is_guaranteed_non_null(pgd.fn.count(Room.room_id), outer) is True
    assert (
        ib_mod._expr_is_guaranteed_non_null(pgd.func("coalesce", Room.number, "x"), outer) is True
    )
    assert ib_mod._expr_is_guaranteed_non_null(pgd.func("upper", Room.number), outer) is False
    assert ib_mod._expr_is_guaranteed_non_null(Room.room_id + 1, outer) is False
    assert ib_mod._expr_references_outer(Room.number, set()) is False
    assert ib_mod._expr_references_outer(123, outer) is False
    assert (
        ib_mod._expr_references_outer(pgd.func("coalesce", Dormitory.name, Room.number), outer)
        is True
    )
    assert ib_mod._expr_references_outer(pgd.func("coalesce", Dormitory.name, "x"), outer) is False

    @dataclass(frozen=True)
    class _DupDto:
        room_id: int

    # resolve_explicit_columns_into: unnamed expr skipped, duplicate name raises ValueError
    assert (
        ib_mod.resolve_explicit_columns_into(_DupDto, [Room.room_id, Room.room_id + 1], set())
        is not None
    )
    with pytest.raises(ValueError, match="Duplicate column name"):
        ib_mod.resolve_explicit_columns_into(_DupDto, [Room.room_id, Room.room_id], set())

    # resolve_explicit_columns_with_includes: non-optional outer scalar & unmatched collection
    @dataclass(frozen=True)
    class _OuterIncDto:
        number: str
        rates: list[Rate]

    with pytest.raises(pgd.errors.QueryBuildError, match="outer-joined table"):
        (
            pgd.select(Dormitory)
            .left_join(Room)
            .columns(Room.number)
            .include(pgd.include(Rate, alias="rates"))
            .into(_OuterIncDto)
        )

    @dataclass(frozen=True)
    class _MissingIncDto:
        dormitory_id: int
        bookings: list[Booking]

    with pytest.raises(pgd.errors.QueryBuildError, match=r"does not match any \.include"):
        (
            pgd.select(Dormitory)
            .columns(Dormitory.dormitory_id)
            .include(pgd.include(Room, alias="rooms"))
            .into(_MissingIncDto)
        )

    # _into_resolver.py: ambiguous include coverage for DTO & _bind_table_col fallback
    @dataclass(frozen=True)
    class _RoomMini:
        room_id: int

    @dataclass(frozen=True)
    class _AmbigIncDto:
        dormitory_id: int
        items: list[_RoomMini]

    with pytest.raises(pgd.errors.QueryBuildError, match="ambiguously matches multiple includes"):
        (
            pgd.select(Dormitory)
            .include(pgd.include(Room, alias="r_one"))
            .include(pgd.include(Room, alias="r_two"))
            .into(_AmbigIncDto)
        )

    class _BareSource:
        pass

    bare_binding = ib_mod.SourceBinding(
        alias="b",
        source=_BareSource(),  # ty: ignore[invalid-argument-type]
        table_cls=Room,
        nullable_via_outer=False,
    )
    bound_expr = ir_mod._bind_table_col(bare_binding, "room_id", Room.room_id)
    assert isinstance(bound_expr, NamedExpr)
    assert bound_expr.name == "room_id"

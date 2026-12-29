"""Edge-case unit tests for Select, Joins, Includes, CTE, DML, Merge, and cov_meta."""

import importlib
from dataclasses import dataclass, replace
from datetime import date
from types import SimpleNamespace
from typing import Any, cast

import pytest

import pgdorm as pgd
from pgdorm.enums import AsofDirection, JoinKind
from pgdorm.model import (
    AliasedExpr,
    ColNode,
    Expr,
    LitNode,
    NamedExpr,
    QueryBuildError,
    Range,
    Table,
)
from tests.test_support.abstract_types import AbstractBareTypeBase
from tests.test_support.dorm import (
    Booking,
    CardPayment,
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Guest,
    GuestReview,
    GuestReviewTag,
    Region,
    Room,
    SpeciesType,
)
from tests.test_support.external_fk_fixtures import ExternalAuthEvent
from tests.test_support.model_fixtures import (
    ClickPayload,
    ExplicitNoneFilterTable,
    MemberProfile,
    ProfilePrefs,
    SoftDeleteNote,
    VectorDoc,
)

_compile_core_mod = importlib.import_module("pgdorm.query._compile._compile_core")
_compile_cte_mod = importlib.import_module("pgdorm.query._compile._compile_cte")
_compile_select_mod = importlib.import_module("pgdorm.query._compile._compile_select")
_compile_select_inc_mod = importlib.import_module("pgdorm.query._compile._compile_select_inc")
_compile_joins_mod = importlib.import_module("pgdorm.query._compile._compile_joins")
_compile_includes_mod = importlib.import_module("pgdorm.query._compile._compile_includes")
_cov_meta_mod = importlib.import_module("pgdorm.query._compile._cov_meta")
_ast_mod = importlib.import_module("pgdorm.query._ast")
_writer_mod = importlib.import_module("pgdorm.query._compile._writer")
_fd = importlib.import_module("pgdorm._compat").frozendict


@dataclass
class _GuestWithReviews:
    guest_id: int
    first_name: str
    reviews: list[GuestReview]


@dataclass
class _DormWithRooms:
    dormitory_id: int
    name: str
    rooms: list[Room]


def test_compile_core_cte_and_select_edge_cases() -> None:
    with pytest.raises(TypeError, match="Unsupported statement type"):
        pgd.compile(object())  # ty: ignore[invalid-argument-type]

    c_mat = pgd.cte("c_mat", pgd.select(Guest).columns(Guest.guest_id), materialized=True)
    c_nomat = pgd.cte("c_nomat", pgd.select(Guest).columns(Guest.guest_id), materialized=False)
    sql_cte = pgd.compile(
        pgd.with_(
            c_mat,
            c_nomat,
            query=pgd.select(Guest)
            .columns(Guest.guest_id, Guest.first_name)
            .include(pgd.include(GuestReview, alias="reviews"))
            .into(_GuestWithReviews),
        )
    ).sql
    assert "AS MATERIALIZED (" in sql_cte
    assert "AS NOT MATERIALIZED (" in sql_cte
    assert sql_cte.count("WITH ") == 1

    locked_with = pgd.with_(c_mat, query=pgd.select(Guest).for_update())
    assert _compile_cte_mod._contains_row_lock(locked_with) is True
    with pytest.raises(QueryBuildError, match="Row-level locking is not allowed"):
        pgd.compile(pgd.union(locked_with, pgd.select(Guest)))
    assert (
        "OFFSET $2"
        in pgd.compile(
            pgd.union_all(
                pgd.select(Guest).columns(Guest.guest_id), pgd.select(Room).columns(Room.room_id)
            )
            .limit(10, allow_unordered=True, reason="unit offset compile test")
            .offset(5)
        ).sql
    )
    assert "/* op:op_inject_tag */" in pgd.compile(pgd.select(Guest).tag("op/*inject*/tag")).sql

    q_join_mixed = (
        pgd.select(Guest)
        .join(Booking)
        .join(c_mat, on=Guest.guest_id == c_mat.col("guest_id"))
        .columns(
            Expr(ColNode(table="guest", name="guest_id", pg_type="int8")).alias("gid"),
            Expr(ColNode(table="guest", name="nonexistent", pg_type="int8")).alias("miss_col"),
            Expr(ColNode(table="other_tbl", name="x", pg_type="int8")).alias("miss_tbl"),
        )
    )
    _ = _compile_core_mod.ast_hydration_target(q_join_mixed)
    assert _compile_core_mod.ast_hydration_target(pgd.select(c_mat)) is None
    empty_sel = _ast_mod.Select(source=None)
    _ = _compile_core_mod._returning_hydration_target(
        _ast_mod.Returning(stmt=empty_sel, returning_items=(Guest.guest_id,))
    )
    _compile_select_mod.validate_row_lock(
        replace(
            pgd.select(Guest).for_update(),
            explicit_columns=(ColNode(table="guest", name="guest_id", pg_type="int8"),),
        )
    )
    with pytest.raises(QueryBuildError, match="Scalar Select requires"):
        pgd.compile(empty_sel)

    fn_q1 = pgd.select_from_func(
        pgd.func("pg_options_to_table", pgd.lit(["a=1"], pg_type=list[str])),
        alias="kv",
        columns=[("k", str), ("v", str)],
    )
    fn_q2 = pgd.select_from_func(
        pgd.func("pg_options_to_table", pgd.lit(["a=1"], pg_type=list[str])),
        alias="kv",
        columns=[("k", str), ("v", str)],
        with_ordinality=True,
    )
    assert "kv.k, kv.v" in pgd.compile(fn_q1).sql
    assert "WITH ORDINALITY AS kv(k, v, ord)" in pgd.compile(fn_q2).sql
    assert "u.id" in pgd.compile(pgd.select(pgd.unnest(id=[1, 2], with_ordinality=False))).sql
    assert (
        "AND (phone > $2 OR phone IS NULL)"
        in pgd.compile(
            pgd.select(Guest)
            .where(Guest.guest_id > 0)
            .order_by(Guest.phone.asc(nulls_last=True))
            .seek_after("555", allow_non_unique_reason="test")
        ).sql
    )
    assert (
        "guest_id > $1"
        in pgd.prepare(
            lambda cursor: pgd.select(Guest).order_by(Guest.guest_id).seek_after(cursor)
        ).sql
    )
    assert (
        "guest_id > $1"
        in pgd.compile(pgd.select(Guest).order_by(Guest.guest_id).seek_after(pgd.lit(5))).sql
    )


def test_select_includes_and_joins_edge_cases() -> None:
    assert (
        _compile_select_inc_mod._pick_base_cte_name(_ast_mod.Select(source=None)) == "_pgd_inc_base"
    )
    q_two = pgd.select(Region).join(Dormitory).join(Room)
    assert _compile_select_inc_mod._find_source_by_alias(q_two, "room") is Room
    assert _compile_select_inc_mod._find_source_by_alias(q_two, "nonexistent") is Region

    sql_inc = pgd.compile(
        pgd.select(Dormitory)
        .columns(Dormitory.dormitory_id, Dormitory.name)
        .include(pgd.include(Room, alias="rooms", limit=3, order_by=Room.number.asc()))
        .order_by(
            Dormitory.name.asc(), Dormitory.region_id.asc(), (Dormitory.dormitory_id + 1).desc()
        )
        .allow_seq_scan(reason="test_scan")
        .into(_DormWithRooms)
    ).sql
    assert all(tok in sql_inc for tok in ("CROSS JOIN LATERAL", "WITH _lim AS", "_ob1"))
    assert (
        "CROSS JOIN LATERAL"
        in pgd.compile(
            pgd.select(Dormitory)
            .columns(Dormitory.dormitory_id, Dormitory.name)
            .include(
                pgd.include(Room, alias="rooms", on=Room.dormitory_id == Dormitory.dormitory_id)
            )
            .into(_DormWithRooms)
        ).sql
    )

    w_inc = _writer_mod.SqlWriter(qualify_cols=True)
    assert "AS r_al" in _compile_includes_mod._temporal_from_ref(w_inc, Room.alias("r_al"), "r_al")
    assert (
        _compile_includes_mod._asof_direction_sql(AsofDirection.BACKWARD_STRICT)[0],
        _compile_includes_mod._asof_direction_sql(AsofDirection.FORWARD)[0],
    ) == ("<", ">=")
    inc_wheres: list[str | pgd.model.ExprBase | pgd.model.ExprNode] = []
    _compile_includes_mod._append_target_filters(SoftDeleteNote, None, inc_wheres, unfiltered=False)
    assert "deleted_at IS NULL" in w_inc.render_conjunction(inc_wheres)
    assert _compile_includes_mod._through_join_cond("th", ("id",), "tgt", ("id",)) == "USING (id)"
    assert (
        _compile_includes_mod._through_join_cond("th", ("tgt_id",), "tgt", ("id",))
        == "ON th.tgt_id = tgt.id"
    )

    sub_expr = pgd.exists(pgd.select(Room).where(Room.dormitory_id == Dormitory.dormitory_id))
    assert all(
        _compile_joins_mod._has_subquery_node(e.node)
        for e in (
            ~sub_expr,
            (Dormitory.dormitory_id > 0) & sub_expr,
            pgd.func("coalesce", pgd.lit(False), sub_expr),
        )
    )
    carrier = _compile_joins_mod._tag_expr(sub_expr, "default_filter", "dormitory")
    assert carrier.node is sub_expr.node
    assert isinstance(carrier, _compile_joins_mod._SubqueryCarrierExpr)
    assert carrier._recompile("public") is sub_expr.node
    assert (
        _compile_joins_mod.default_filter_predicate(ExplicitNoneFilterTable, unfiltered=False)
        is None
    )
    assert (
        _compile_joins_mod.default_filter_predicate(SoftDeleteNote.alias("sd"), unfiltered=False)
        is not None
    )
    c_remapped = _compile_joins_mod._remap_node_table(
        ColNode(table="soft_delete_note", name="deleted_at", pg_type="timestamptz"),
        "soft_delete_note",
        "sd",
    )
    lit_n = LitNode(value=1, pg_type="int4")
    assert isinstance(c_remapped, ColNode)
    assert c_remapped.table == "sd"
    assert _compile_joins_mod._remap_node_table(lit_n, "a", "b") is lit_n

    for cols, with_ord, needle in [
        ((), False, "WHERE FALSE"),
        ((), True, "cast(NULL AS BIGINT) AS ord"),
        ((["a", "b"], ["c"]), False, "VALUES"),
        ((["a"],), True, "cast(1 AS BIGINT)"),
    ]:
        u_arr = _ast_mod.UnnestSource(
            alias_name="ua",
            columns=_fd({"tags": cols}),
            col_types=_fd({"tags": "text[]"}),
            with_ordinality=with_ord,
        )
        assert needle in pgd.compile(pgd.select(u_arr)).sql

    assert (
        "payment_method_type_id"
        in pgd.compile(
            pgd.select(Booking)
            .semi_join(CardPayment, on=CardPayment.booking_id == Booking.booking_id)
            .allow_seq_scan(reason="test")
        ).sql
    )
    assert (
        "deleted_at IS NULL"
        in pgd.compile(
            pgd.select(Booking)
            .semi_join(SoftDeleteNote, on=SoftDeleteNote.soft_delete_note_id == Booking.booking_id)
            .allow_seq_scan(reason="test")
        ).sql
    )
    bare_semi = _ast_mod.SemiAntiJoinSpec(
        target=Room, resolved_pair=None, on_expr=None, where_expr=None, negated=False
    )
    bare_sel = pgd.select(Dormitory)
    bare_sel_with_sa = bare_sel.__replace__(semi_anti_joins=(bare_semi,))
    assert "WHERE EXISTS (\n  SELECT 1\n  FROM ops.room\n)" in pgd.compile(bare_sel_with_sa).sql


def test_insert_dml_merge_and_cov_meta_edge_cases() -> None:
    with pytest.raises(QueryBuildError, match="matched 0 columns"):
        pgd.compile(
            pgd.insert(Region)
            .values(pgd.Create(Region, code="EU", name="Europe"))
            .on_conflict_do_update(Region.code, by_name=True, exclude=(Region.name,))
        )
    assert "DEFAULT VALUES" in pgd.compile(pgd.insert(ExplicitNoneFilterTable)).sql
    with pytest.raises(QueryBuildError, match=r"no \.values"):
        pgd.compile(pgd.insert(VectorDoc))
    ins_mixed = pgd.compile(
        pgd.insert_many(
            Region,
            [
                Region(region_id=10, code="EU", name="Europe"),
                pgd.Create(Region, code="AF", name="Africa"),
            ],
        )
    ).sql
    assert "VALUES" in ins_mixed
    assert "DEFAULT" in ins_mixed
    assert (
        "WHERE"
        not in pgd.compile(
            pgd.update(Region).set(name="All").allow_full_table(reason="bulk_reset")
        ).sql
    )
    assert "WHERE" not in pgd.compile(pgd.delete(Region).allow_full_table(reason="bulk_clean")).sql
    assert (
        "payment_method_type_id"
        in pgd.compile(
            pgd.update_many(
                CardPayment,
                [{"payment_id": 1, "amount": 500}],
                key=CardPayment.payment_id,
                fields=(CardPayment.amount,),
                by_name=True,
            )
        ).sql
    )
    c_ids = pgd.cte("c_ids", pgd.select(Region).columns(Region.region_id))
    assert (
        "FROM c_ids"
        in pgd.compile(
            pgd.with_(
                c_ids,
                query=pgd.update(Region)
                .from_(c_ids)
                .set(name="Renamed")
                .where(Region.region_id == c_ids.col("region_id")),
            )
        ).sql
    )
    assert (
        "deleted_at IS NULL"
        in pgd.compile(
            pgd.update(SoftDeleteNote)
            .set(body="clean")
            .where(SoftDeleteNote.soft_delete_note_id == 1)
        ).sql
    )

    m_base = (
        pgd.merge(CardPayment)
        .using(pgd.select(CardPayment).columns(CardPayment.payment_id, CardPayment.amount))
        .on(CardPayment.payment_id)
        .when_matched_update(amount=pgd.lit(100))
    )
    assert "payment_method_type_id" in pgd.compile(m_base).sql
    assert (
        "ON t.payment_id = $2"
        in pgd.compile(replace(m_base, on_pairs=(), on_pred=CardPayment.payment_id == 1)).sql
    )
    u_sd = pgd.select(SoftDeleteNote).columns(
        SoftDeleteNote.soft_delete_note_id, SoftDeleteNote.body
    )
    assert (
        "deleted_at IS NULL"
        in pgd.compile(
            pgd.merge(SoftDeleteNote)
            .using(pgd.union(u_sd, u_sd))
            .on(SoftDeleteNote.soft_delete_note_id)
            .when_matched_update(body=pgd.lit("updated"))
        ).sql
    )

    extract_ack = _cov_meta_mod.extract_unprobeable_ack_reason
    extract_cols = _cov_meta_mod.extract_coverage_cols

    def extract_nn(stmt: Any) -> tuple[tuple[str, tuple[str, ...]], ...]:
        return extract_cols(stmt)[0]

    pq_ack = pgd.prepare(
        pgd.select(Guest).tag("ack_q").timeout(1.5).allow_unprobeable(reason="smoke")
    )
    bq_ack = pq_ack.bind()
    assert (bq_ack.op_tag, bq_ack.timeout_ms, bq_ack.unprobeable_ack_reason) == (
        "ack_q",
        1500,
        "smoke",
    )
    assert (
        extract_ack(None),
        extract_ack(pq_ack),
        extract_ack(bq_ack),
        extract_ack(pgd.select(Guest)),
    ) == (None, "smoke", "smoke", None)
    assert (
        extract_ack(pgd.delete(Region).where(Region.region_id == 1).returning(Region.region_id))
        is None
    )
    nn_m, rng_m = extract_cols(pgd.select(Booking))
    assert any(k == "booking" for k, _ in nn_m)
    assert any(k == "booking" for k, _ in rng_m)

    nn_d: dict[str, tuple[str, ...]] = {}
    rng_d: dict[str, tuple[str, ...]] = {}
    _cov_meta_mod._record_table("not_a_table", nn_d, rng_d)
    _cov_meta_mod._record_table(SpeciesType, nn_d, rng_d)
    _cov_meta_mod._record_table(AbstractBareTypeBase, nn_d, rng_d)
    assert "species_type" in nn_d
    assert extract_nn(pgd.select_expr(pgd.lit(1))) == ()
    _cov_meta_mod._walk_expr_subqueries(object(), nn_d, rng_d)
    assert "booking" in dict(
        extract_nn(
            pgd.select(Guest).where(
                pgd.in_subquery(
                    Guest.guest_id, pgd.select(Booking).columns(Booking.primary_guest_id)
                )
            )
        )
    )
    assert "region" in dict(
        extract_nn(
            pgd.insert(Region).from_select(
                pgd.select(Region).columns(Region.code, Region.name),
                columns=(Region.code, Region.name),
            )
        )
    )
    q_mrg_rows = (
        pgd.merge(Region)
        .using_rows([pgd.Create(Region, code="EU", name="Europe")])
        .on(Region.code)
        .when_matched_update(name=pgd.lit("EU2"))
    )
    assert "MERGE INTO" in pgd.compile(q_mrg_rows).sql
    assert "region" in dict(extract_nn(q_mrg_rows))
    assert extract_nn(_ast_mod.Truncate(table=Region)) == ()
    assert "guest" in dict(extract_nn(pq_ack))
    assert "guest" in dict(extract_nn(pq_ack.bind()))
    assert (
        extract_nn(
            pgd.select_from_func(pgd.func("generate_series", pgd.lit(1), pgd.lit(2)), alias="gs")
        )
        == ()
    )
    assert extract_nn(pgd.select_expr(pgd.lit(1))) == ()
    assert "room" in dict(
        extract_nn(
            pgd.select(Dormitory).join_lateral(
                pgd.lateral(pgd.select(Room).columns(Room.room_id), alias="lr")
            )
        )
    )
    assert "payment" in dict(
        extract_nn(
            pgd.select(Booking).semi_join(
                CardPayment, on=CardPayment.booking_id == Booking.booking_id
            )
        )
    )
    assert "room" in dict(extract_nn(pgd.merge(Region).using(pgd.select(Room))))
    _cov_meta_mod._record_source_cov(pgd.unnest(x=[1]), nn_d, rng_d)
    nn_th = dict(
        extract_nn(
            replace(
                pgd.select(Guest),
                includes=(
                    _ast_mod.IncludeSpec(
                        target=GuestReviewTag,
                        alias="tags",
                        parent_cols=("guest_id",),
                        child_cols=("guest_review_tag_id",),
                        through=GuestReview,
                    ),
                ),
            )
        )
    )
    assert "guest_review" in nn_th
    assert "guest_review_tag" in nn_th

    c_empty = pgd.cte("c_empty", pgd.select(Guest).columns(Guest.phone))
    rc_empty_base = pgd.recursive_cte(
        "rc_eb",
        base=pgd.select(Guest).columns(Guest.phone),
        step=lambda r: pgd.select(r).columns(r.col("phone")),
    )
    c_unnamed = pgd.cte("c_un", pgd.select(Guest).columns(pgd.fn.count()))
    for cte_k, cte_obj in [
        ("cte:c_empty", c_empty),
        ("cte:rc_eb", rc_empty_base),
        ("cte:c_un", c_unnamed),
    ]:
        assert cte_k not in dict(extract_nn(pgd.with_(cte_obj, query=pgd.select(cte_obj))))
    assert (
        _cov_meta_mod._infer_query_non_null_cols(
            pgd.delete(Region).allow_full_table(reason="x"), {}
        )
        == ()
    )
    empty_sel = _ast_mod.Select(source=None)
    assert _cov_meta_mod._infer_select_non_null_cols(empty_sel, {}) == ()
    assert (
        _cov_meta_mod._infer_select_non_null_cols(pgd.select(Guest).right_join(Booking), {}) == ()
    )
    assert _cov_meta_mod._infer_select_non_null_cols(
        pgd.select(pgd.cte("c_nn", pgd.select(Guest).columns(Guest.guest_id))),
        {"cte:c_nn": ("guest_id",)},
    ) == ("guest_id",)
    assert _cov_meta_mod._infer_select_non_null_cols(pgd.select(pgd.unnest(x=[1])), {}) == ()
    assert (
        _cov_meta_mod._col_node_non_null(
            ColNode(table=None, name="x", pg_type="int4"), {}, set(), has_grouping_sets=False
        )
        is False
    )
    named_col = NamedExpr(ColNode(table="c_nn", name="guest_id", pg_type="int8"), name="guest_id")
    assert _cov_meta_mod._proj_item_non_null(
        named_col, {"cte:c_nn": ("guest_id",)}, set(), has_grouping_sets=False
    ) == ("guest_id", True)
    assert _cov_meta_mod._proj_item_non_null(
        named_col, {"cte:c_nn": ("guest_id",)}, set(), has_grouping_sets=True
    ) == ("guest_id", False)
    assert _cov_meta_mod._proj_item_non_null(
        NamedExpr(LitNode(value=1, pg_type="int4"), name="one"), {}, set(), has_grouping_sets=False
    ) == ("one", False)
    assert _cov_meta_mod._proj_item_non_null(pgd.lit(1), {}, set(), has_grouping_sets=False) == (
        None,
        True,
    )
    assert _cov_meta_mod._proj_item_non_null(
        AliasedExpr(node=LitNode(value=None, pg_type=None, is_null_lit=True), alias_name="n"),
        {},
        set(),
        has_grouping_sets=False,
    ) == ("n", False)
    assert _cov_meta_mod._outer_nullable_aliases(empty_sel) == set()
    assert FrontDeskNote.__pg_optimistic_lock__ is True
    assert VectorDoc.__default_filter__() is not None
    assert Range(date(2026, 1, 1), date(2026, 1, 2)) is not None
    assert JoinKind.INNER.value == "inner"
    assert Table is not None
    assert DoorEvent.__pg_partition_by__ is not None


def test_homogeneous_fast_path_and_bind_edge_cases() -> None:
    helpers_mod = importlib.import_module("pgdorm.query._compile._helpers")
    re_mod = importlib.import_module("pgdorm.query._compile._row_extract")

    with pytest.raises(TypeError, match="boolean value"):
        pgd.compile(pgd.select(Guest).where(Guest.guest_id.in_any([True])))

    @dataclass
    class _PartialGuest:
        first_name: str

    @dataclass
    class _AuthEventDto:
        auth_user_id: int

    @dataclass
    class _UnsetGuestDto:
        email: str
        first_name: str
        last_name: str
        phone: str | object | None = pgd.UNSET

    @dataclass
    class _ProfileDto:
        prefs: ProfilePrefs
        payload: ClickPayload

    @dataclass
    class _ExprRegionDto:
        code: str
        name: object

    with pytest.raises(pgd.errors.QueryBuildError, match="missing required column"):
        pgd.compile(pgd.insert_many(Guest, [_PartialGuest(first_name="A")], by_name=True))
    for bad_fn in (
        lambda: pgd.insert_many(
            Guest,
            [
                Guest(email="a@h.org", first_name="A", last_name="B"),
                Guest(guest_id=2, email=pgd.lit("b@h.org"), first_name="B", last_name="C"),
            ],
        ),
        lambda: pgd.insert_many(
            Region,
            [
                _ExprRegionDto(code="EX1", name=pgd.func.lower("Alpha")),
                _ExprRegionDto(code="EX2", name=pgd.func.lower("Beta")),
            ],
            by_name=True,
        ),
        lambda: pgd.insert_many(
            Region,
            [_ExprRegionDto(code="EX3", name="Gamma"), _ExprRegionDto(code="EX4", name="Delta")],
            by_name=True,
            name=pgd.func.lower("Override"),
        ),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match="does not support SQL Expr"):
            pgd.compile(bad_fn())

    copy_ok = helpers_mod.prepare_copy_in(
        Guest,
        [
            {"guest_id": 1, "email": "A@H.ORG", "first_name": "A", "last_name": "B"},
            {"guest_id": 2, "email": "B@H.ORG", "first_name": "B", "last_name": "C"},
        ],
        by_name=False,
    )
    assert copy_ok is not None
    assert copy_ok.column_arrays[1] == ["a@h.org", "b@h.org"]
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one populated column"):
        helpers_mod.prepare_copy_in(Guest, [{}, {}], by_name=True)
    copy_hom = helpers_mod.prepare_copy_in(
        Guest, [Guest(email="MIXED@H.ORG", first_name="M", last_name="N")]
    )
    assert copy_hom is not None
    assert copy_hom.column_arrays[0] == ["mixed@h.org"]

    assert Guest.email.type_decorator is not None
    arr_dec = importlib.import_module("pgdorm.model._expr._setting")._ArrayDecorator(
        Guest.email.type_decorator
    )
    arr_col = SimpleNamespace(pg_type="text[]", type_decorator=arr_dec)
    assert re_mod.apply_col_decorator_list(
        cast(Any, SimpleNamespace(col=arr_col, decorator=arr_col.type_decorator)),
        [["A@H.ORG", "B@H.ORG"]],
    ) == [["a@h.org", "b@h.org"]]
    assert (
        "task_kind_type_id"
        in pgd.compile(
            pgd.insert_many(
                ExternalAuthEvent,
                [ExternalAuthEvent(auth_user_id=1), ExternalAuthEvent(auth_user_id=2)],
            )
        ).sql
    )
    assert (
        "task_kind_type_id"
        in pgd.compile(
            pgd.insert_many(ExternalAuthEvent, [_AuthEventDto(auth_user_id=3)], by_name=True)
        ).sql
    )
    assert (
        "INSERT INTO"
        in pgd.compile(
            pgd.insert_many(
                Guest,
                [
                    _UnsetGuestDto(
                        email="u1@h.org", first_name="U", last_name="One", phone=pgd.UNSET
                    ),
                    _UnsetGuestDto(email="u2@h.org", first_name="U", last_name="Two", phone="555"),
                ],
                by_name=True,
            )
        ).sql
    )
    sql_fac = pgd.compile(
        pgd.insert_many(
            MemberProfile,
            [_ProfileDto(prefs=ProfilePrefs(theme="dark"), payload=ClickPayload(target="btn"))],
            by_name=True,
            exclude=(MemberProfile.opt_prefs,),
            opt_audit=None,
        )
    ).sql
    assert "audit" in sql_fac
    assert "opt_audit" in sql_fac

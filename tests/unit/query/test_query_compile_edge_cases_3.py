"""Edge-case unit tests for Select, Joins, Includes, CTE, DML, Merge, and cov_meta."""

import importlib
from dataclasses import dataclass, replace
from datetime import date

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
from tests.test_support.model_fixtures import (
    ExplicitNoneFilterTable,
    SoftDeleteNote,
    VectorDoc,
)

_compile_core_mod = importlib.import_module("pgdorm.query._compile._compile_core")
_compile_cte_mod = importlib.import_module("pgdorm.query._compile._compile_cte")
_compile_select_mod = importlib.import_module("pgdorm.query._compile._compile_select")
_compile_select_inc_mod = importlib.import_module("pgdorm.query._compile._compile_select_inc")
_compile_joins_mod = importlib.import_module("pgdorm.query._compile._compile_joins")
_compile_includes_mod = importlib.import_module("pgdorm.query._compile._compile_includes")
_compile_insert_mod = importlib.import_module("pgdorm.query._compile._compile_insert")
_compile_merge_mod = importlib.import_module("pgdorm.query._compile._compile_merge")
_cov_meta_mod = importlib.import_module("pgdorm.query._compile._cov_meta")
_ast_mod = importlib.import_module("pgdorm.query._ast")
_fd = importlib.import_module("pgdorm._compat").frozendict


@dataclass
class _GuestWithReviews:
    guest_id: int
    first_name: str
    reviews: list[GuestReview]


@dataclass
class _ReviewWithTags:
    guest_review_id: int
    tags: list[GuestReviewTag]


@dataclass
class _DormWithRooms:
    dormitory_id: int
    name: str
    rooms: list[Room]


def test_compile_core_cte_and_select_edge_cases() -> None:
    with pytest.raises(TypeError, match="Unsupported statement type"):
        pgd.compile(object())  # ty: ignore[invalid-argument-type]

    # _merge_with_clauses when WithQuery wraps a Select.include() (body starts with WITH)
    c_mat = pgd.cte("c_mat", pgd.select(Guest).columns(Guest.guest_id), materialized=True)
    c_nomat = pgd.cte("c_nomat", pgd.select(Guest).columns(Guest.guest_id), materialized=False)
    q_inc_with_cte = pgd.with_(
        c_mat,
        c_nomat,
        query=pgd.select(Guest)
        .columns(Guest.guest_id, Guest.first_name)
        .include(GuestReview, alias="reviews")
        .into(_GuestWithReviews),
    )
    compiled = pgd.compile(q_inc_with_cte)
    assert "AS MATERIALIZED (" in compiled.sql
    assert "AS NOT MATERIALIZED (" in compiled.sql
    assert compiled.sql.count("WITH ") == 1

    # _contains_row_lock on WithQuery and non-query object
    locked_with = pgd.with_(c_mat, query=pgd.select(Guest).for_update())
    assert _compile_cte_mod._contains_row_lock(locked_with) is True
    assert _compile_cte_mod._contains_row_lock(object()) is False
    with pytest.raises(QueryBuildError, match="Row-level locking is not allowed"):
        pgd.compile(pgd.union(locked_with, pgd.select(Guest)))

    # SetOp with .offset(...)
    setop_off = pgd.compile(
        pgd.union_all(
            pgd.select(Guest).columns(Guest.guest_id),
            pgd.select(Room).columns(Room.room_id),
        )
        .limit(10)
        .offset(5)
    )
    assert "OFFSET $2" in setop_off.sql

    # _sanitize_op_tag with comment delimiters
    tagged = pgd.compile(pgd.select(Guest).tag("op/*inject*/tag"))
    assert "/* op:op_inject_tag */" in tagged.sql

    # _select_source_tables with concrete join + CTE join, _select_hydration_target non-concrete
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

    # _returning_hydration_target when inner stmt has no concrete table
    empty_sel = _ast_mod.Select(source=None)
    fake_ret = _ast_mod.Returning(stmt=empty_sel, returning_items=(Guest.guest_id,))
    _ = _compile_core_mod._returning_hydration_target(fake_ret)

    # validate_row_lock skipping non-ExprBase in explicit_columns
    q_lock_non_expr = replace(
        pgd.select(Guest).for_update(),
        explicit_columns=(ColNode(table="guest", name="guest_id", pg_type="int8"),),
    )
    _compile_select_mod.validate_row_lock(q_lock_non_expr)

    # Scalar select with no columns raises QueryBuildError
    with pytest.raises(QueryBuildError, match="Scalar Select requires"):
        pgd.compile(empty_sel)

    # select_from_func with column_defs (with and without ordinality)
    fn_q1 = pgd.select_from_func(
        pgd.func("jsonb_each_text", pgd.lit("{}")),
        alias="kv",
        columns=[("k", str), ("v", str)],
    )
    assert "kv.k, kv.v" in pgd.compile(fn_q1).sql
    fn_q2 = pgd.select_from_func(
        pgd.func("jsonb_each_text", pgd.lit("{}")),
        alias="kv",
        columns=[("k", str), ("v", str)],
        with_ordinality=True,
    )
    assert "WITH ORDINALITY AS kv(k, v, ord)" in pgd.compile(fn_q2).sql

    # Unnest projection without ordinality
    u_no_ord = pgd.unnest(id=[1, 2], with_ordinality=False)
    assert "u.id" in pgd.compile(pgd.select(u_no_ord)).sql

    # Seek with nullable single-col OR predicate + extra WHERE (triggers parenthesization)
    q_seek_or = (
        pgd.select(Guest)
        .where(Guest.guest_id > 0)
        .order_by(Guest.phone.asc(nulls_last=True))
        .seek_after("555", allow_non_unique_reason="test")
    )
    assert "AND (phone > $2 OR phone IS NULL)" in pgd.compile(q_seek_or).sql

    # Seek with UntypedParamRef and ExprBase
    pq_seek = pgd.prepare(
        lambda cursor: pgd.select(Guest).order_by(Guest.guest_id).seek_after(cursor)
    )
    assert "guest_id > $1" in pq_seek.sql
    q_seek_expr = pgd.select(Guest).order_by(Guest.guest_id).seek_after(pgd.lit(5))
    assert "guest_id > $1" in pgd.compile(q_seek_expr).sql


def test_select_includes_and_joins_edge_cases() -> None:
    # _pick_base_cte_name with source=None
    assert (
        _compile_select_inc_mod._pick_base_cte_name(_ast_mod.Select(source=None)) == "_pgd_inc_base"
    )

    # _find_source_by_alias with 2nd join match and fallback to root source
    q_two_joins = pgd.select(Region).join(Dormitory).join(Room)
    assert _compile_select_inc_mod._find_source_by_alias(q_two_joins, "room") is Room
    assert _compile_select_inc_mod._find_source_by_alias(q_two_joins, "nonexistent") is Region

    # Include with ORDER BY on projected col, unprojected col, and expr + allow_seq_scan + limit
    q_inc_ob = (
        pgd.select(Dormitory)
        .columns(Dormitory.dormitory_id, Dormitory.name)
        .include(Room, alias="rooms", limit=3, order_by=Room.number.asc())
        .order_by(
            Dormitory.name.asc(), Dormitory.region_id.asc(), (Dormitory.dormitory_id + 1).desc()
        )
        .allow_seq_scan(reason="test_scan")
        .into(_DormWithRooms)
    )
    sql_inc = pgd.compile(q_inc_ob).sql
    assert "CROSS JOIN LATERAL" in sql_inc
    assert "WITH _lim AS" in sql_inc
    assert "_ob1" in sql_inc

    # Include with custom on_expr (no fk_table) hits lint_include_specs False branch
    q_inc_on = (
        pgd.select(Dormitory)
        .columns(Dormitory.dormitory_id, Dormitory.name)
        .include(Room, alias="rooms", on=Room.dormitory_id == Dormitory.dormitory_id)
        .into(_DormWithRooms)
    )
    assert "CROSS JOIN LATERAL" in pgd.compile(q_inc_on).sql

    # _compile_includes helpers: TableAlias, asof directions, target filters, through join cond
    w_inc = importlib.import_module("pgdorm.query._compile._writer").SqlWriter(qualify_cols=True)
    assert "AS r_al" in _compile_includes_mod._temporal_from_ref(w_inc, Room.alias("r_al"), "r_al")
    assert _compile_includes_mod._asof_direction_sql(AsofDirection.BACKWARD_STRICT)[0] == "<"
    assert _compile_includes_mod._asof_direction_sql(AsofDirection.FORWARD)[0] == ">="
    inc_wheres: list[str] = []
    _compile_includes_mod._append_target_filters(
        w_inc, SoftDeleteNote, None, inc_wheres, unfiltered=False
    )
    assert any("deleted_at IS NULL" in p for p in inc_wheres)
    assert _compile_includes_mod._through_join_cond("th", ("id",), "tgt", ("id",)) == "USING (id)"
    assert _compile_includes_mod._through_join_cond("th", ("tgt_id",), "tgt", ("id",)) == (
        "ON th.tgt_id = tgt.id"
    )

    # _compile_joins: subquery carrier, single-child/seq walk, tag_expr, rebind alias
    sub_expr = pgd.exists(pgd.select(Room).where(Room.dormitory_id == Dormitory.dormitory_id))
    neg_sub = ~sub_expr
    nested_and = (Dormitory.dormitory_id > 0) & sub_expr
    nested_func = pgd.func("coalesce", pgd.lit(False), sub_expr)
    assert _compile_joins_mod._has_subquery_node(neg_sub.node) is True
    assert _compile_joins_mod._has_subquery_node(nested_and.node) is True
    assert _compile_joins_mod._has_subquery_node(nested_func.node) is True
    carrier = _compile_joins_mod._tag_expr(sub_expr, "default_filter", "dormitory")
    assert carrier.node is sub_expr.node
    assert isinstance(carrier, _compile_joins_mod._SubqueryCarrierExpr)
    assert carrier._recompile("public") is sub_expr.node

    # default_filter_predicate on ExplicitNoneFilterTable (fn is None), aliased SoftDeleteNote
    assert (
        _compile_joins_mod.default_filter_predicate(ExplicitNoneFilterTable, unfiltered=False)
        is None
    )
    sd_alias = SoftDeleteNote.alias("sd")
    rebound = _compile_joins_mod.default_filter_predicate(sd_alias, unfiltered=False)
    assert rebound is not None
    # _remap_node_table on ColNode directly vs non-ColNode
    c_remapped = _compile_joins_mod._remap_node_table(
        ColNode(table="soft_delete_note", name="deleted_at", pg_type="timestamptz"),
        "soft_delete_note",
        "sd",
    )
    assert isinstance(c_remapped, ColNode)
    assert c_remapped.table == "sd"
    lit_n = LitNode(value=1, pg_type="int4")
    assert _compile_joins_mod._remap_node_table(lit_n, "a", "b") is lit_n

    # _render_array_unnest_values: empty and non-empty with and without ordinality
    u_arr_empty = _ast_mod.UnnestSource(
        alias_name="ua",
        columns=_fd({"tags": ()}),
        col_types=_fd({"tags": "text[]"}),
        with_ordinality=False,
    )
    assert "WHERE FALSE" in pgd.compile(pgd.select(u_arr_empty)).sql
    u_arr_empty_ord = _ast_mod.UnnestSource(
        alias_name="ua",
        columns=_fd({"tags": ()}),
        col_types=_fd({"tags": "text[]"}),
        with_ordinality=True,
    )
    assert "cast(NULL AS BIGINT) AS ord" in pgd.compile(pgd.select(u_arr_empty_ord)).sql
    u_arr_vals = _ast_mod.UnnestSource(
        alias_name="ua",
        columns=_fd({"tags": (["a", "b"], ["c"])}),
        col_types=_fd({"tags": "text[]"}),
        with_ordinality=False,
    )
    assert "VALUES" in pgd.compile(pgd.select(u_arr_vals)).sql
    u_arr_vals_ord = _ast_mod.UnnestSource(
        alias_name="ua",
        columns=_fd({"tags": (["a"],)}),
        col_types=_fd({"tags": "text[]"}),
        with_ordinality=True,
    )
    assert "cast(1 AS BIGINT)" in pgd.compile(pgd.select(u_arr_vals_ord)).sql

    # Semi-join with STI target, default_filter target, and empty all_parts
    q_semi_sti = (
        pgd.select(Booking)
        .semi_join(CardPayment, on=CardPayment.booking_id == Booking.booking_id)
        .allow_seq_scan(reason="test")
    )
    assert "payment_method_type_id" in pgd.compile(q_semi_sti).sql
    q_semi_df = (
        pgd.select(Booking)
        .semi_join(SoftDeleteNote, on=SoftDeleteNote.soft_delete_note_id == Booking.booking_id)
        .allow_seq_scan(reason="test")
    )
    assert "deleted_at IS NULL" in pgd.compile(q_semi_df).sql
    bare_semi = _ast_mod.SemiAntiJoinSpec(
        target=Room, resolved_pair=None, on_expr=None, where_expr=None, negated=False
    )
    w_bare = importlib.import_module("pgdorm.query._compile._writer").SqlWriter()
    semi_sqls = _compile_joins_mod.render_semi_anti_predicates(
        w_bare, (bare_semi,), allow_seq_scan=True, unfiltered=False
    )
    assert "WHERE" not in semi_sqls[0]


def test_insert_dml_and_merge_edge_cases() -> None:
    # on_conflict_do_update(by_name=True) matching 0 columns raises QueryBuildError
    with pytest.raises(QueryBuildError, match="matched 0 columns"):
        pgd.compile(
            pgd.insert(Region)
            .values(pgd.Create(Region, code="EU", name="Europe"))
            .on_conflict_do_update(Region.code, by_name=True, exclude=(Region.name,))
        )

    # _compile_insert_no_values -> DEFAULT VALUES and column with has_default=True
    assert "DEFAULT VALUES" in pgd.compile(pgd.insert(ExplicitNoneFilterTable)).sql
    with pytest.raises(QueryBuildError, match=r"no \.values"):
        pgd.compile(pgd.insert(VectorDoc))

    # insert_many with mixed explicit/omitted identity col triggers values fallback + DEFAULT
    ins_mixed = pgd.compile(
        pgd.insert_many(
            Region,
            [
                Region(region_id=10, code="EU", name="Europe"),
                pgd.Create(Region, code="AF", name="Africa"),
            ],
        )
    )
    assert "VALUES" in ins_mixed.sql
    assert "DEFAULT" in ins_mixed.sql

    # UPDATE and DELETE with allow_full_table (empty where_parts) + CTE in FROM/USING
    upd_full = pgd.compile(pgd.update(Region).set(name="All").allow_full_table(reason="bulk_reset"))
    assert "WHERE" not in upd_full.sql
    del_full = pgd.compile(pgd.delete(Region).allow_full_table(reason="bulk_clean"))
    assert "WHERE" not in del_full.sql

    # update_many on STI subclass (CardPayment) hits sti_p is not None
    upd_many_sti = pgd.compile(
        pgd.update_many(
            CardPayment,
            [{"payment_id": 1, "amount": 500}],
            key=CardPayment.payment_id,
            fields=(CardPayment.amount,),
            by_name=True,
        )
    )
    assert "payment_method_type_id" in upd_many_sti.sql

    # UPDATE ... FROM cte hits non-concrete extra_source skip in _dml_where_parts
    c_ids = pgd.cte("c_ids", pgd.select(Region).columns(Region.region_id))
    upd_cte = pgd.compile(
        pgd.with_(
            c_ids,
            query=pgd.update(Region)
            .from_(c_ids)
            .set(name="Renamed")
            .where(Region.region_id == c_ids.col("region_id")),
        )
    )
    assert "FROM c_ids" in upd_cte.sql

    # UPDATE on table with __default_filter__ hits _dml_where_parts df_p
    upd_df = pgd.compile(
        pgd.update(SoftDeleteNote).set(body="clean").where(SoftDeleteNote.soft_delete_note_id == 1)
    )
    assert "deleted_at IS NULL" in upd_df.sql

    # MERGE edge cases: on_pred, STI target, default_filter target, ReadQuery non-concrete/same
    m_base = (
        pgd.merge(CardPayment)
        .using(pgd.select(CardPayment).columns(CardPayment.payment_id, CardPayment.amount))
        .on(CardPayment.payment_id)
        .when_matched_update(amount=pgd.lit(100))
    )
    m_sti = pgd.compile(m_base)
    assert "payment_method_type_id" in m_sti.sql
    m_on_pred = pgd.compile(replace(m_base, on_pairs=(), on_pred=CardPayment.payment_id == 1))
    assert "ON t.payment_id = $2" in m_on_pred.sql

    m_df = pgd.compile(
        pgd.merge(SoftDeleteNote)
        .using(
            pgd.union(
                pgd.select(SoftDeleteNote).columns(
                    SoftDeleteNote.soft_delete_note_id, SoftDeleteNote.body
                ),
                pgd.select(SoftDeleteNote).columns(
                    SoftDeleteNote.soft_delete_note_id, SoftDeleteNote.body
                ),
            )
        )
        .on(SoftDeleteNote.soft_delete_note_id)
        .when_matched_update(body=pgd.lit("updated"))
    )
    assert "deleted_at IS NULL" in m_df.sql


def test_cov_meta_edge_cases() -> None:
    extract_ack = _cov_meta_mod.extract_unprobeable_ack_reason
    extract_meta = _cov_meta_mod.extract_coverage_meta
    extract_nn = _cov_meta_mod.extract_not_null_cols

    assert extract_ack(None) is None
    q_ack = pgd.select(Guest).allow_unprobeable(reason="smoke")
    pq_ack = pgd.prepare(q_ack)
    assert extract_ack(pq_ack) == "smoke"
    assert extract_ack(pq_ack.bind()) == "smoke"
    assert extract_ack(pgd.select(Guest)) is None
    assert (
        extract_ack(pgd.delete(Region).where(Region.region_id == 1).returning(Region.region_id))
        is None
    )

    nn_m, rng_m, rollup_m = extract_meta(pgd.select(Booking))
    assert any(k == "booking" for k, _ in nn_m)
    assert any(k == "booking" for k, _ in rng_m)
    assert rollup_m == {}

    # _record_table non-concrete & table without schema / empty not_null
    nn_d: dict[str, tuple[str, ...]] = {}
    rng_d: dict[str, tuple[str, ...]] = {}
    _cov_meta_mod._record_table("not_a_table", nn_d, rng_d)
    assert nn_d == {}
    _cov_meta_mod._record_table(SpeciesType, nn_d, rng_d)
    assert "species_type" in nn_d
    _cov_meta_mod._record_table(AbstractBareTypeBase, nn_d, rng_d)

    # _walk_expr_subqueries with InSubqueryNode & unknown object
    q_in_sub = pgd.select(Guest).where(
        pgd.in_subquery(Guest.guest_id, pgd.select(Booking).columns(Booking.primary_guest_id))
    )
    nn_in = dict(extract_nn(q_in_sub))
    assert "booking" in nn_in
    _cov_meta_mod._walk_expr_subqueries(object(), nn_d, rng_d)

    # DML walks: Insert.from_select, Merge.using_rows (source=None), Truncate, Prepared/Bound
    q_ins_sel = pgd.insert(Region).from_select(
        pgd.select(Region).columns(Region.code, Region.name), columns=(Region.code, Region.name)
    )
    assert "region" in dict(extract_nn(q_ins_sel))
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

    # Select walks: FuncSource, scalar select (source=None), lateral join, include with through
    q_fn = pgd.select_from_func(pgd.func("generate_series", pgd.lit(1), pgd.lit(2)), alias="gs")
    assert extract_nn(q_fn) == ()
    assert extract_nn(pgd.select_expr(pgd.lit(1))) == ()
    q_lat = pgd.select(Dormitory).join_lateral(
        pgd.lateral(pgd.select(Room).columns(Room.room_id), alias="lr")
    )
    assert "room" in dict(extract_nn(q_lat))
    q_semi = pgd.select(Booking).semi_join(
        CardPayment, on=CardPayment.booking_id == Booking.booking_id
    )
    assert "payment" in dict(extract_nn(q_semi))
    _cov_meta_mod._record_source_cov(pgd.select(Room), nn_d, rng_d)
    assert "room" in nn_d
    _cov_meta_mod._record_source_cov(pgd.unnest(x=[1]), nn_d, rng_d)

    q_inc_through = replace(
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
    nn_th = dict(extract_nn(q_inc_through))
    assert "guest_review" in nn_th
    assert "guest_review_tag" in nn_th

    # CTE not-null inference: empty Cte, RecursiveCte empty base/intersection, non-Select query
    c_empty = pgd.cte("c_empty", pgd.select(Guest).columns(Guest.phone))
    assert "cte:c_empty" not in dict(extract_nn(pgd.with_(c_empty, query=pgd.select(c_empty))))

    rc_empty_base = pgd.recursive_cte(
        "rc_eb",
        base=pgd.select(Guest).columns(Guest.phone),
        step=lambda r: pgd.select(r).columns(r.col("phone")),
    )
    assert "cte:rc_eb" not in dict(
        extract_nn(pgd.with_(rc_empty_base, query=pgd.select(rc_empty_base)))
    )

    assert (
        _cov_meta_mod._infer_query_non_null_cols(
            pgd.delete(Region).allow_full_table(reason="x"), {}
        )
        == ()
    )

    # _explicit_non_null_cols with unaliased count() (name is None, non_null is True)
    c_unnamed = pgd.cte("c_un", pgd.select(Guest).columns(pgd.count()))
    assert "cte:c_un" not in dict(extract_nn(pgd.with_(c_unnamed, query=pgd.select(c_unnamed))))

    # _infer_select_non_null_cols: source=None, RIGHT JOIN, CTE source, Unnest source
    empty_sel = _ast_mod.Select(source=None)
    assert _cov_meta_mod._infer_select_non_null_cols(empty_sel, {}) == ()
    q_right = pgd.select(Guest).right_join(Booking)
    assert _cov_meta_mod._infer_select_non_null_cols(q_right, {}) == ()
    c_nn = pgd.cte("c_nn", pgd.select(Guest).columns(Guest.guest_id))
    assert _cov_meta_mod._infer_select_non_null_cols(
        pgd.select(c_nn), {"cte:c_nn": ("guest_id",)}
    ) == ("guest_id",)
    assert _cov_meta_mod._infer_select_non_null_cols(pgd.select(pgd.unnest(x=[1])), {}) == ()

    # _col_node_non_null, _named_item_non_null, _proj_item_non_null edge cases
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
    named_lit = NamedExpr(LitNode(value=1, pg_type="int4"), name="one")
    assert _cov_meta_mod._proj_item_non_null(named_lit, {}, set(), has_grouping_sets=False) == (
        "one",
        False,
    )
    assert _cov_meta_mod._proj_item_non_null(pgd.lit(1), {}, set(), has_grouping_sets=False) == (
        None,
        True,
    )
    assert _cov_meta_mod._proj_item_non_null(object(), {}, set(), has_grouping_sets=False) == (
        None,
        False,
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
    from dataclasses import dataclass

    from tests.test_support.external_fk_fixtures import ExternalAuthEvent
    from tests.test_support.model_fixtures import ClickPayload, MemberProfile, ProfilePrefs

    helpers_mod = importlib.import_module("pgdorm.query._compile._helpers")

    # 1. _bind._coerce_elem_list error without ctx_prefix (IN = ANY array bind)
    with pytest.raises(TypeError, match="boolean value"):
        pgd.compile(pgd.select(Guest).where(Guest.guest_id.in_any([True])))

    # 2. Homogeneous by_name missing required column
    @dataclass
    class _PartialGuest:
        first_name: str

    with pytest.raises(pgd.QueryBuildError, match="missing required column"):
        pgd.compile(pgd.insert_many(Guest, [_PartialGuest(first_name="A")], by_name=True))

    # 3. Non-homogeneous fallback ExprBase rejection in compile_insert_many_body
    with pytest.raises(pgd.QueryBuildError, match="does not support SQL Expr"):
        pgd.compile(
            pgd.insert_many(
                Guest,
                [
                    Guest(email="a@h.org", first_name="A", last_name="B"),
                    Guest(
                        guest_id=2,
                        email=pgd.lit("b@h.org"),
                        first_name="B",
                        last_name="C",
                    ),
                ],
            )
        )

    # 4. _helpers._check_copy_in_consistency (non-default col skip + consistent default + empty)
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
    with pytest.raises(pgd.QueryBuildError, match="at least one populated column"):
        helpers_mod.prepare_copy_in(Guest, [{}, {}], by_name=True)

    # 5. Homogeneous Table copy_in hitting apply_col_decorator_list (Guest.email + array decorator)
    copy_hom = helpers_mod.prepare_copy_in(
        Guest,
        [Guest(email="MIXED@H.ORG", first_name="M", last_name="N")],
    )
    assert copy_hom is not None
    assert copy_hom.column_arrays[0] == ["mixed@h.org"]

    from types import SimpleNamespace
    from typing import Any, cast

    from tests.test_support.dorm import LowerEmail

    re_mod = importlib.import_module("pgdorm.query._compile._row_extract")
    arr_col = SimpleNamespace(pg_type="text[]", type_decorator=LowerEmail())
    arr_cm = SimpleNamespace(col=arr_col, decorator=arr_col.type_decorator)
    assert re_mod.apply_col_decorator_list(cast(Any, arr_cm), [["A@H.ORG", "B@H.ORG"]]) == [
        ["a@h.org", "b@h.org"]
    ]

    # 6. Homogeneous STI variant Table + DTO rows (disc_col injection)
    @dataclass
    class _AuthEventDto:
        auth_user_id: int

    sti_tbl = pgd.compile(
        pgd.insert_many(
            ExternalAuthEvent,
            [ExternalAuthEvent(auth_user_id=1), ExternalAuthEvent(auth_user_id=2)],
        )
    )
    assert "task_kind_type_id" in sti_tbl.sql
    sti_dto = pgd.compile(
        pgd.insert_many(ExternalAuthEvent, [_AuthEventDto(auth_user_id=3)], by_name=True)
    )
    assert "task_kind_type_id" in sti_dto.sql

    # 7. Homogeneous DTO with UNSET value (aborts fast path cleanly) + default_factory col
    @dataclass
    class _UnsetGuestDto:
        email: str
        first_name: str
        last_name: str
        phone: str | object | None = pgd.UNSET

    c_unset = pgd.compile(
        pgd.insert_many(
            Guest,
            [
                _UnsetGuestDto(email="u1@h.org", first_name="U", last_name="One", phone=pgd.UNSET),
                _UnsetGuestDto(email="u2@h.org", first_name="U", last_name="Two", phone="555"),
            ],
            by_name=True,
        )
    )
    assert "INSERT INTO" in c_unset.sql

    @dataclass
    class _ProfileDto:
        prefs: ProfilePrefs
        payload: ClickPayload

    c_fac = pgd.compile(
        pgd.insert_many(
            MemberProfile,
            [_ProfileDto(prefs=ProfilePrefs(theme="dark"), payload=ClickPayload(target="btn"))],
            by_name=True,
            exclude=(MemberProfile.opt_prefs,),
            opt_audit=None,
        )
    )
    assert "audit" in c_fac.sql
    assert "opt_audit" in c_fac.sql

    @dataclass
    class _ExprRegionDto:
        code: str
        name: object

    with pytest.raises(pgd.QueryBuildError, match="does not support SQL Expr"):
        pgd.compile(
            pgd.insert_many(
                Region,
                [
                    _ExprRegionDto(code="EX1", name=pgd.func.lower("Alpha")),
                    _ExprRegionDto(code="EX2", name=pgd.func.lower("Beta")),
                ],
                by_name=True,
            )
        )
    with pytest.raises(pgd.QueryBuildError, match="does not support SQL Expr"):
        pgd.compile(
            pgd.insert_many(
                Region,
                [
                    _ExprRegionDto(code="EX3", name="Gamma"),
                    _ExprRegionDto(code="EX4", name="Delta"),
                ],
                by_name=True,
                name=pgd.func.lower("Override"),
            )
        )

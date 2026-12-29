"""Unit tests for SQL coverage AST extraction, nullability, safety, DML, joins, and subqueries."""

import importlib
from types import SimpleNamespace
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.enums import GroupByKind, JoinKind, LateralJoinKind, SqlBranchKind
from pgdorm.model import (
    AtTimeZoneNode,
    BetweenNode,
    BoolCombineNode,
    CaseNode,
    CastNode,
    ColNode,
    CompareNode,
    ExcludedNode,
    ExistsNode,
    Expr,
    ExprNode,
    FuncNode,
    InAnyNode,
    InSubqueryNode,
    LikeNode,
    LitNode,
    OldNewNode,
    ParamNode,
    SubqueryNode,
    TableInfo,
    TupleNode,
    UnaryOpNode,
)
from tests.test_support.dorm import Booking, Dormitory, Guest, Region, Room


def _mod(name: str) -> Any:
    return importlib.import_module(name)


_ast_mod = _mod("pgdorm.query._ast")
_dml_mod = _mod("pgdorm.query._compile._coverage_dml")
_expr_mod = _mod("pgdorm.query._compile._coverage_expr")
_walk_mod = _mod("pgdorm.query._compile._coverage_expr")
_ext_mod = _mod("pgdorm.query._compile._coverage_extract")
_join_mod = _mod("pgdorm.query._compile._coverage_joins")
_null_mod = _mod("pgdorm.query._compile._coverage_nullability")
_safe_mod = _mod("pgdorm.query._compile._coverage_safety")
_st_mod = _mod("pgdorm.query._compile._coverage_select")
_setop_mod = _mod("pgdorm.query._compile._coverage_setop_cte")
_subq_mod = _mod("pgdorm.query._compile._coverage_subquery")
_types_mod = _mod("pgdorm.query._compile._coverage_types")
_writer_mod = _mod("pgdorm.query._compile._writer")
_internal_mod = _mod("pgdorm.query._internal")

CteRef = _ast_mod.CteRef
FuncSource = _ast_mod.FuncSource
JoinSpec = _ast_mod.JoinSpec
LateralJoinSpec = _ast_mod.LateralJoinSpec
LateralSource = _ast_mod.LateralSource
Merge = _ast_mod.Merge
Returning = _ast_mod.Returning
Select = _ast_mod.Select
WithQuery = _ast_mod.WithQuery
WriteWithQuery = _ast_mod.WriteWithQuery
_has_nulls_not_distinct = _dml_mod._has_nulls_not_distinct
_insert_source_cte_sql = _dml_mod._insert_source_cte_sql
_rewrite_excluded_to_s = _dml_mod._rewrite_excluded_to_s
_target_conflict_cols = _dml_mod._target_conflict_cols
emit_insert_probes = _dml_mod.emit_insert_probes
ExprExtractEnv = _expr_mod.ExprExtractEnv
extract_predicate_branches = _expr_mod.extract_predicate_branches
extract_value_expr_branches = _expr_mod.extract_value_expr_branches
_as_node = _walk_mod._as_node
assignment_subs = _walk_mod.assignment_subs
collect_subquery_nodes = _walk_mod.collect_subquery_nodes
direct_children = _walk_mod.direct_children
expr_nodes = _walk_mod.expr_nodes
replace_nodes_by_eq = _walk_mod.replace_nodes_by_eq
replace_nodes_by_id = _walk_mod.replace_nodes_by_id
substitute_col_exprs = _walk_mod.substitute_col_exprs
_compile_dml_probe = _ext_mod._compile_dml_probe
_render_subquery_cb = _ext_mod._render_subquery_cb
_unwrap_stmt_and_returning = _ext_mod._unwrap_stmt_and_returning
inspect_compiled_coverage = _ext_mod.inspect_compiled_coverage
_build_join_match_items = _join_mod._build_join_match_items
_wrapped_marker_join_sql = _join_mod._wrapped_marker_join_sql
render_cov_join_clause = _join_mod.render_cov_join_clause
render_from_source = _join_mod.render_from_source
NullContext = _null_mod.NullContext
_col_key_of = _null_mod._col_key_of
_infer_query_not_null_cols = _null_mod._infer_query_not_null_cols
_is_range_expr = _null_mod._is_range_expr
compute_grouping_nullified_cols = _null_mod.compute_grouping_nullified_cols
compute_join_nullified_tables = _null_mod.compute_join_nullified_tables
infer_cte_not_null_cols = _null_mod.infer_cte_not_null_cols
is_non_null_expr = _null_mod.is_non_null_expr
check_probe_safety = _safe_mod.check_probe_safety
has_unknown_functions = _safe_mod.has_unknown_functions
_render_group_by = _st_mod._render_group_by
_emit_query_probes = _setop_mod._emit_query_probes
emit_correlated_select_probe = _subq_mod.emit_correlated_select_probe
is_correlated_select = _subq_mod.is_correlated_select
ProbeBuilderState = _types_mod.ProbeBuilderState
SqlWriter = _writer_mod.SqlWriter
compile_statement = _internal_mod.compile_statement


def prepare_coverage_probe(stmt: object, spec: object = None) -> Any:
    try:
        compiled = compile_statement(stmt)
    except ValueError, TypeError, pgd.errors.QueryBuildError:
        compiled = SimpleNamespace(stmt_ast=stmt, params=(), param_names=(), search_path=None)
    return inspect_compiled_coverage(compiled, spec)


def test_dml_values_fallback_nulls_not_distinct_and_conflict_edge_cases() -> None:
    # 1. INSERT with Expr value triggers _values_source_cte_sql (Dormitory Guest, 0 local tables)
    expr_row = Guest(email=pgd.func.lower("A@B.C"), first_name="A", last_name="B")
    ins_expr = pgd.insert(Guest).values(expr_row).on_conflict_do_nothing(Guest.email)
    probe = prepare_coverage_probe(
        ins_expr,
        spec={"not_null_cols": (), "range_cols": (), "safe_functions": (), "strict": False},
    )
    assert probe.probe_sql is not None
    assert "VALUES" in probe.probe_sql

    # 2. INSERT with empty rows via InsertMany
    ins_empty = pgd.insert_many(Guest, [])
    probe_empty = prepare_coverage_probe(ins_empty)
    assert probe_empty.probe_sql is None or "WHERE false" in probe_empty.probe_sql

    # 3. NULLS NOT DISTINCT constraint & index helpers + ON CONFLICT DO NOTHING
    fake_nnd_uq = SimpleNamespace(
        __pg_meta__=TableInfo(
            resolved_uniques=(SimpleNamespace(columns=("code",), nulls_not_distinct=True),),  # ty: ignore[invalid-argument-type]
        ),
    )
    assert _has_nulls_not_distinct(fake_nnd_uq, ("code",)) is True
    assert _has_nulls_not_distinct(fake_nnd_uq, ("missing_col",)) is False
    ix_ns = SimpleNamespace(unique=True, columns=("tag",), nulls_not_distinct=True)
    fake_nnd_ix = SimpleNamespace(__pg_meta__=TableInfo(resolved_indexes=(ix_ns,)))  # ty: ignore[invalid-argument-type]
    assert _has_nulls_not_distinct(fake_nnd_ix, ("tag",)) is True
    assert len(_target_conflict_cols(Guest, ())) >= 2

    # NND conflict set inside emit_insert_probes
    nnd_tbl = type(
        "NndFake",
        (),
        {
            "__pg_meta__": TableInfo(
                schema="desk",
                table="guest",
                pk_order=("guest_id",),
                columns=Guest.__pg_columns__,
                resolved_uniques=(SimpleNamespace(columns=("email",), nulls_not_distinct=True),),  # ty: ignore[invalid-argument-type]
            ),
        },
    )
    assert len(_target_conflict_cols(nnd_tbl, ())) >= 2
    oc_stub = SimpleNamespace(
        target_cols=("email",), target_items=(), target_where=None, kind="nothing"
    )
    oc_stub.update_where, oc_stub.update_assignments = None, ()
    fake_nnd_ins = SimpleNamespace(
        table=nnd_tbl,
        row_value=Guest(email="a@b.c", first_name="A", last_name="B"),
        rows=(),
        by_name=False,
        exclude_cols=(),
        overrides=(),
        on_conflict=oc_stub,
    )
    st_nnd = ProbeBuilderState(search_path=None, strict=False, safe_functions=frozenset())
    parts_nnd: list[object] = []
    emit_insert_probes(
        fake_nnd_ins, (), st_nnd, SqlWriter(), NullContext(), parts_nnd, _render_subquery_cb
    )
    assert parts_nnd
    empty_ins = SimpleNamespace(
        table=nnd_tbl, row_value={}, rows=(), by_name=True, exclude_cols=(), overrides=()
    )
    assert _dml_mod._insert_source_cte_sql(empty_ins, SqlWriter(), _render_subquery_cb)[1] == ()
    p_dto = prepare_coverage_probe(
        pgd.insert(
            pgd.Create(Guest, email="u@b.c", first_name="U", last_name="S")
        ).on_conflict_do_nothing(Guest.email)
    )
    assert p_dto.probe_sql is not None
    p_arr = prepare_coverage_probe(
        pgd.insert(Room)
        .values(
            dormitory_id=1,
            number="1A",
            floor=1,
            room_category_type_id=1,
            max_guests=2,
            amenities=["tub"],
        )
        .on_conflict_do_nothing(Room.dormitory_id, Room.number)
    )
    assert p_arr.probe_sql is not None
    assert "VALUES" in p_arr.probe_sql

    ins_do_nothing_any = (
        pgd.insert(Guest)
        .values(Guest(email="c1@b.c", first_name="C", last_name="One"))
        .on_conflict_do_nothing()
    )
    p_any = prepare_coverage_probe(ins_do_nothing_any)
    assert p_any.probe_sql is not None

    # 4. ON CONFLICT DO UPDATE with compound EXCLUDED where + FuncNode + literal assignment
    ins_upsert = (
        pgd.insert(Guest)
        .values(Guest(email="c1@b.c", first_name="C", last_name="One", peanut_points=5))
        .on_conflict_do_update(
            Guest.email,
            peanut_points=99,
            where=(
                (pgd.excluded(Guest.peanut_points) > 1)
                & (pgd.excluded(Guest.peanut_points) < 100)
                & (pgd.func.lower(pgd.excluded(Guest.first_name)) == "c")
            ),
        )
    )
    p_up = prepare_coverage_probe(ins_upsert)
    assert p_up.probe_sql is not None

    # Direct _rewrite_excluded_to_s on BoolCombineNode & FuncNode
    ex = ExcludedNode(name="score")
    rewritten = _rewrite_excluded_to_s(
        BoolCombineNode(op="AND", items=(FuncNode(name="abs", args=(ex,)),))
    )
    assert isinstance(rewritten, BoolCombineNode)

    # 5. UpdateMany returns empty PreparedProbe & is safe
    um = pgd.update_many(
        Guest,
        [Guest(guest_id=1, email="a@b.c", first_name="A", last_name="B", peanut_points=2)],
        fields=(Guest.peanut_points,),
    )
    assert check_probe_safety(um) is None
    assert prepare_coverage_probe(um).branches == ()


def test_expr_walk_and_any_param_edge_cases() -> None:
    c = ColNode(table="g", name="score")
    lit1 = LitNode(value=1)
    lit2 = LitNode(value=2)
    btw = BetweenNode(expr=c, low=lit1, high=lit2, negated=False)
    atz = AtTimeZoneNode(expr=c, tz=LitNode(value="UTC"))
    tup = TupleNode(items=(c, lit1))
    un = UnaryOpNode(op="-", operand=c)
    bc = BoolCombineNode(op="AND", items=(CompareNode(op="=", left=c, right=lit1),))
    fn = FuncNode(name="abs", args=(c,))
    cs = CaseNode(whens=((CompareNode(op="=", left=c, right=lit1), lit2),), else_expr=lit1)
    insq = InSubqueryNode(left=c, payload=pgd.select(Region), negated=False)

    assert _as_node(c) is c
    assert direct_children(btw) == [c, lit1, lit2]
    assert direct_children(atz) == [c, LitNode(value="UTC")]
    assert direct_children(tup) == [c, lit1]
    assert direct_children(insq) == [c]

    found: list[ExprNode] = []
    collect_subquery_nodes(insq, found)
    collect_subquery_nodes(insq, found)  # duplicate branch
    assert len(found) == 1

    subs: dict[str, ExprNode] = {"score": lit2}
    assert isinstance(substitute_col_exprs(un, subs), UnaryOpNode)
    assert isinstance(substitute_col_exprs(bc, subs), BoolCombineNode)
    assert isinstance(substitute_col_exprs(fn, subs), FuncNode)
    assert isinstance(replace_nodes_by_id(un, {id(c): lit2}), UnaryOpNode)
    assert isinstance(replace_nodes_by_eq(bc, [(c, lit2)]), BoolCombineNode)
    assert isinstance(replace_nodes_by_eq(un, [(c, lit2)]), UnaryOpNode)
    assert isinstance(replace_nodes_by_eq(cs, [(c, lit2)]), CaseNode)

    # = ANY(param) with scalar pg_type (non-[]) and with pg_type=None
    q_any_scalar = pgd.select(Guest).where(Guest.email.in_any(pgd.param("emails", str)))
    assert prepare_coverage_probe(q_any_scalar).branches

    # Direct InAnyNode with ParamNode(pg_type=None)
    p_none = ParamNode(name="p", pg_type=None)  # ty: ignore[invalid-argument-type]
    q_any_none = pgd.select(Guest).where(
        Expr(InAnyNode(left=Guest.email.node, right=p_none, negated=False))
    )
    assert prepare_coverage_probe(q_any_none).branches


def test_extract_wrappers_joins_merge_and_sugar_edge_cases() -> None:
    # PreparedQuery, BoundQuery, and WithQuery(Returning) unwrapping
    pq = pgd.prepare(pgd.select(Guest).where(Guest.country == pgd.param("c", str)))
    assert prepare_coverage_probe(pq).branches
    assert prepare_coverage_probe(pq.bind("PT")).branches

    # Subquery callback: SetOp, WithQuery, and unsupported TypeError
    w = SqlWriter()
    s1 = pgd.select(Region).columns(Region.code).where(Region.code == "EU")
    s2 = pgd.select(Region).columns(Region.code).where(Region.code == "AF")
    setop_q = s1.union(s2)
    assert "UNION" in _render_subquery_cb(w, setop_q, False)
    cte_r = pgd.cte("r_cte", s1)
    wq = pgd.with_(cte_r, query=pgd.select(cte_r).columns(cte_r.col("code")))
    assert "WITH" in _render_subquery_cb(w, wq, False)
    with pytest.raises(TypeError, match="Unsupported read subquery AST"):
        _render_subquery_cb(w, object(), False)

    # SetOp chained (nested SetOp inside SetOp) + SetOp inside CTE
    s3 = pgd.select(Region).columns(Region.code).where(Region.code == "AS")
    chained = setop_q.intersect(s3)
    assert prepare_coverage_probe(chained).probe_sql is not None
    cte_setop = pgd.cte("u_cte", setop_q)
    assert (
        prepare_coverage_probe(
            pgd.with_(cte_setop, query=pgd.select(cte_setop).columns(cte_setop.col("code")))
        ).probe_sql
        is not None
    )

    # Joins: FuncSource, RIGHT JOIN, FULL JOIN, LEFT JOIN USING, CROSS JOIN, INNER LATERAL
    fs = FuncSource(func_expr=pgd.func.generate_series(1, 3), alias_name="gs")
    assert "generate_series" in render_from_source(SqlWriter(), fs)
    with pytest.raises(Exception, match="Unsupported coverage FROM source"):
        render_from_source(SqlWriter(), object())

    q_right = (
        pgd.select(Dormitory)
        .columns(Dormitory.code, Room.number)
        .right_join(Room, on=Dormitory.dormitory_id == Room.dormitory_id)
    )
    assert "_cov_jl" in (prepare_coverage_probe(q_right).probe_sql or "")
    q_using = pgd.select(Dormitory).columns(Dormitory.code, Room.number).left_join(Room)
    assert "USING" in (prepare_coverage_probe(q_using).probe_sql or "")
    q_cross = pgd.select(Dormitory).columns(Dormitory.code, Region.code).cross_join(Region)
    assert prepare_coverage_probe(q_cross).branches == ()

    # render_cov_join_clause with alias_remap + ON None (cross/true)
    w_remap = SqlWriter(alias_remap={"c1": "_cov_nc_c1"})
    fake_join = JoinSpec(kind=JoinKind.INNER, target=CteRef(name="c1"))
    assert "ON true" in render_cov_join_clause(w_remap, fake_join)

    # INNER lateral join (non-LEFT)
    lat_sub = (
        pgd.select(Room)
        .columns(Room.room_id)
        .where(Room.dormitory_id == Dormitory.dormitory_id)
        .order_by(Room.room_id.asc())
        .limit(1)
    )
    q_lat_inner = (
        pgd.select(Dormitory)
        .columns(Dormitory.code)
        .join_lateral(pgd.lateral(lat_sub, alias="lat_r"))
    )
    assert prepare_coverage_probe(q_lat_inner).probe_sql is not None

    # semi_join with explicit on= expression
    q_semi = (
        pgd.select(Dormitory)
        .columns(Dormitory.code)
        .semi_join(Room, on=Room.dormitory_id == Dormitory.dormitory_id)
    )
    assert prepare_coverage_probe(q_semi).probe_sql is not None

    # include() 1:N with where= and M:N through= (both with and without where=)
    from tests.test_support.dorm import BookingGuest

    inc_probe = prepare_coverage_probe(
        pgd.select(Booking)
        .include(Guest, through=BookingGuest, alias="companions", where=Guest.peanut_points > 0)
        .include(Guest, through=BookingGuest, alias="all_companions")
        .include(BookingGuest, alias="bg_rows", where=BookingGuest.guest_id > 0)
    )
    assert inc_probe.probe_sql is not None
    assert "booking_guest" in inc_probe.probe_sql

    # Multi-join prefix_nulls propagation (LEFT + RIGHT + LATERAL)
    q_multi_null = (
        pgd.select(Dormitory)
        .columns(Dormitory.code)
        .left_join(Room, on=Dormitory.dormitory_id == Room.dormitory_id)
        .right_join(Region, on=Dormitory.region_id == Region.region_id)
        .join_lateral(pgd.lateral(lat_sub, alias="lat_after_outer"))
    )
    assert prepare_coverage_probe(q_multi_null).probe_sql is not None

    # SELECT DISTINCT ... ORDER BY ... LIMIT (triggers stage-6 distinct + order_by projection)
    q_dist_ob = (
        pgd.select(Guest)
        .columns(pgd.fn.coalesce(Guest.country, "XX"))
        .distinct()
        .where(Guest.peanut_points > 0)
        .order_by(Guest.country)
        .limit(5)
    )
    assert "_cov_ob0" in (prepare_coverage_probe(q_dist_ob).probe_sql or "")
    assert _render_group_by(pgd.select(Guest).columns(Guest.country), SqlWriter()) == ""

    # MERGE: Select source, on_never, custom on_pred, literal assignment, and empty when_clauses
    m_sel = (
        pgd.merge(Guest)
        .using(pgd.select(Guest).columns(Guest.email, Guest.last_name))
        .on(Guest.email)
        .when_matched_update(peanut_points=pgd.lit(10))
    )
    assert prepare_coverage_probe(m_sel).probe_sql is not None
    m_never = pgd.merge(Guest).using(Guest).on_never().when_not_matched_do_nothing()
    assert prepare_coverage_probe(m_never).probe_sql is not None
    m_pred = Merge(
        table=Guest,
        source=Guest,
        on_pred=(Guest.email == Guest.email),
        when_clauses=m_sel.when_clauses,
    )
    assert prepare_coverage_probe(m_pred).probe_sql is not None
    m_empty = Merge(table=Guest, source=Guest, when_clauses=())
    assert prepare_coverage_probe(m_empty).branches == ()


def test_nullability_safety_and_subquery_edge_cases() -> None:
    # Nullability: range_cols, CastNode range, unqualified ColNode, coalesce, ExcludedNode,
    # OldNewNode, AtTimeZoneNode, BetweenNode, BoolCombineNode, GroupingSets, CteRef, SetOp,
    # sourceless Select
    ctx = NullContext(
        not_null_cols={"g": frozenset({"score", "ts"})},
        range_cols={"g": frozenset({"stay"})},
        default_table="g",
        excluded_table="g",
    )
    assert _is_range_expr(ColNode(table="g", name="stay"), ctx) is True
    assert (
        _is_range_expr(CastNode(expr=ColNode(table="g", name="x"), pg_type="int4range"), ctx)
        is True
    )
    assert (
        is_non_null_expr(
            ColNode(table=None, name="score"),
            NullContext(not_null_cols={"g": frozenset({"score"})}),
        )
        is True
    )
    assert (
        is_non_null_expr(
            FuncNode(
                name="coalesce",
                args=(ColNode(table="g", name="missing"), ColNode(table="g", name="score")),
            ),
            ctx,
        )
        is True
    )
    assert is_non_null_expr(ExcludedNode(name="score"), ctx) is True
    assert is_non_null_expr(OldNewNode(qualifier="NEW", name="score"), ctx) is True
    assert (
        is_non_null_expr(
            AtTimeZoneNode(expr=ColNode(table="g", name="ts"), tz=LitNode(value="UTC")), ctx
        )
        is True
    )
    assert (
        is_non_null_expr(
            BetweenNode(
                expr=ColNode(table="g", name="score"),
                low=LitNode(value=1),
                high=LitNode(value=5),
                negated=False,
            ),
            ctx,
        )
        is True
    )
    assert (
        is_non_null_expr(
            BoolCombineNode(
                op="AND",
                items=(
                    CompareNode(
                        op="=", left=ColNode(table="g", name="score"), right=LitNode(value=1)
                    ),
                ),
            ),
            ctx,
        )
        is True
    )

    assert _col_key_of(LitNode(value=1)) is None
    empty_gs = SimpleNamespace(sets=())
    q_gs = SimpleNamespace(group_by_items=(empty_gs,))
    assert compute_grouping_nullified_cols(q_gs) == frozenset()

    assert infer_cte_not_null_cols(CteRef(name="g"), ctx) == frozenset({"score", "ts"})
    assert infer_cte_not_null_cols(object(), ctx) == frozenset()
    s1 = pgd.select(Region).columns(Region.code)
    s2 = pgd.select(Region).columns(Region.code)
    cte_u = pgd.cte("u", s1.union(s2))
    assert isinstance(infer_cte_not_null_cols(cte_u, ctx), frozenset)
    cte_bare = pgd.cte("b", pgd.select_expr(pgd.lit(1).alias("one")))
    assert isinstance(infer_cte_not_null_cols(cte_bare, ctx), frozenset)

    # Safety: set_returning_expr, Between/AtTimeZone/Tuple children, volatile in JOIN ON /
    # LATERAL / SEMI JOIN / INSERT FROM SELECT / CTE, and has_unknown_functions
    vol = pgd.func.my_mystery_fn(Guest.guest_id)
    assert has_unknown_functions(pgd.select(Guest).where(vol == 1)) is True
    assert has_unknown_functions(pgd.select(Guest).where(Guest.guest_id == 1)) is False
    assert (
        check_probe_safety(pgd.select(Guest).where(pgd.func.generate_series(1, 2) > 0))
        == "set_returning_expr:generate_series"
    )
    assert check_probe_safety(pgd.select(Guest).where(Guest.peanut_points.between(1, 10))) is None
    assert (
        check_probe_safety(
            pgd.select(Guest).where(pgd.tuple_(Guest.guest_id, Guest.peanut_points) == (1, 2))
        )
        is None
    )
    assert (
        check_probe_safety(
            pgd.select(Guest).where(
                Expr(AtTimeZoneNode(expr=Guest.created_at.node, tz=LitNode(value="UTC")))
                == Guest.created_at
            )
        )
        is None
    )
    assert (
        check_probe_safety(
            pgd.select(Dormitory).join(
                Room, on=(Dormitory.dormitory_id == Room.dormitory_id) & (pgd.func.random() > 0)
            )
        )
        is not None
    )
    assert (
        check_probe_safety(
            pgd.select(Dormitory).join_lateral(
                pgd.lateral(
                    pgd.select(Room).columns(Room.room_id).where(pgd.func.random() > 0), alias="rl"
                )
            )
        )
        is not None
    )
    assert (
        check_probe_safety(
            pgd.select(Dormitory).semi_join(
                Room, on=(Room.dormitory_id == Dormitory.dormitory_id) & (pgd.func.random() > 0)
            )
        )
        is not None
    )
    assert (
        check_probe_safety(
            pgd.insert(Region).from_select(
                pgd.select(Region).columns(Region.code, Region.name).where(pgd.func.random() > 0),
                columns=(Region.code, Region.name),
            )
        )
        is not None
    )
    bad_cte = pgd.cte("bad", pgd.select(Region).columns(Region.code).where(pgd.func.random() > 0))
    assert (
        check_probe_safety(
            pgd.with_(bad_cte, query=pgd.select(bad_cte).columns(bad_cte.col("code")))
        )
        is not None
    )

    # Correlated subquery with JOIN, LATERAL, IN-subquery, GROUP BY, HAVING + duplicate & SetOp subq
    inner_corr = (
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .join(Dormitory, on=Booking.dormitory_id == Dormitory.dormitory_id)
        .join_lateral(
            pgd.lateral(
                pgd.select(Region)
                .columns(Region.region_id)
                .order_by(Region.region_id.asc())
                .limit(1),
                alias="lr",
            )
        )
        .where(Booking.primary_guest_id == Guest.guest_id)
        .where(
            Expr(
                InSubqueryNode(
                    left=Dormitory.region_id.node,
                    payload=pgd.select(Region).columns(Region.region_id),
                    negated=False,
                )
            )
        )
        .group_by(Booking.booking_id)
        .having(pgd.func.count() > 0)
    )
    assert is_correlated_select(inner_corr) is True
    # Duplicate subquery node + SetOp subquery payload
    sq = pgd.exists(
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .where(Booking.primary_guest_id == Guest.guest_id)
    )
    q_dup_sq = pgd.select(Guest).columns(Guest.guest_id).where(sq & sq)
    assert prepare_coverage_probe(q_dup_sq).probe_sql is not None
    q_setop_sq = (
        pgd.select(Guest)
        .columns(Guest.guest_id)
        .where(Expr(SubqueryNode(payload=s1.union(s2))) == "EU")
    )
    assert prepare_coverage_probe(q_setop_sq).probe_sql is not None
    assert LateralJoinKind.INNER is not None


def test_remaining_compiler_branch_edge_cases() -> None:
    # 1. DML: empty rows, no-pk/empty-unique conflict sets, empty valid_sets
    w = SqlWriter()
    sql_empty, cols_empty = _insert_source_cte_sql(
        pgd.insert_many(Guest, []), w, _render_subquery_cb
    )
    assert "WHERE false" in sql_empty
    assert cols_empty == ()

    no_key_tbl = type(
        "NoKeyTbl",
        (),
        {
            "__pg_meta__": TableInfo(
                schema="s",
                table="no_key",
                resolved_uniques=(SimpleNamespace(columns=()),),  # ty: ignore[invalid-argument-type]
            ),
        },
    )
    assert _target_conflict_cols(no_key_tbl, ()) == []
    oc_empty = SimpleNamespace(target_cols=(), target_items=(), target_where=None)
    oc_empty.action, oc_empty.where, oc_empty.update_assignments = "nothing", None, ()
    fake_ins = SimpleNamespace(
        table=no_key_tbl, row_value=None, rows=(SimpleNamespace(),), on_conflict=oc_empty
    )
    st = ProbeBuilderState(search_path=None, strict=False, safe_functions=frozenset())
    emit_insert_probes(fake_ins, (), st, SqlWriter(), NullContext(), [], _render_subquery_cb)

    # 2. _coverage_expr: InAnyNode scalar/None pg_type, ExistsNode only_agg_args & subq_hook=None
    st_strict = ProbeBuilderState(search_path=None, strict=True, safe_functions=frozenset())
    env_plain = ExprExtractEnv(state=st_strict, writer=SqlWriter(), ctx=NullContext(), items=[])
    extract_predicate_branches(
        InAnyNode(
            left=ColNode(table="g", name="email"),
            right=ParamNode(name="p", pg_type="text"),
            negated=False,
        ),
        env=env_plain,
        clause_kind=SqlBranchKind.WHERE_CLAUSE,
        pred_kind=SqlBranchKind.WHERE_PREDICATE,
    )
    extract_predicate_branches(
        InAnyNode(
            left=ColNode(table="g", name="email"),
            right=ParamNode(name="p", pg_type=None),  # ty: ignore[invalid-argument-type]
            negated=False,
        ),
        env=env_plain,
        clause_kind=SqlBranchKind.WHERE_CLAUSE,
        pred_kind=SqlBranchKind.WHERE_PREDICATE,
    )
    ex_node = ExistsNode(payload=pgd.select(Region), negated=False)
    extract_value_expr_branches(ex_node, env=env_plain)
    env_agg = ExprExtractEnv(
        state=st, writer=SqlWriter(), ctx=NullContext(), items=[], only_agg_args=True
    )
    extract_value_expr_branches(ex_node, env=env_agg)

    # 3. _coverage_expr_walk: LikeNode children, ExprNode in assignment_subs, expr_nodes
    lk = LikeNode(
        expr=ColNode(table="g", name="email"),
        pattern=LitNode(value="%a%"),
        escape=LitNode(value="\\"),
        negated=False,
        ilike=False,
    )
    assert len(direct_children(lk)) == 3
    assert "c" in assignment_subs([("c", ColNode(table="g", name="x"))], Guest)
    assert expr_nodes([123, ColNode(table="g", name="x")]) == [ColNode(table="g", name="x")]

    # 4. _coverage_extract: _unwrap_stmt_and_returning wrappers & unknown DML body
    pq = pgd.prepare(pgd.select(Region))
    assert _unwrap_stmt_and_returning(pq)[0] == pq._stmt
    assert _unwrap_stmt_and_returning(pq.bind())[0] == pq._stmt
    cte1 = pgd.cte("c1", pgd.select(Region).columns(Region.code))
    ret_wq = WithQuery(
        ctes=(cte1,), query=Returning(stmt=pgd.delete(Region), returning_items=(Region.code,))
    )
    unw_wq, unw_ret = _unwrap_stmt_and_returning(ret_wq)
    assert isinstance(unw_wq, WriteWithQuery)
    assert unw_ret == (Region.code,)
    assert _compile_dml_probe(object(), (), st, SqlWriter(), NullContext()).branches == ()

    # 5. _coverage_joins: UnnestSource, constant ON true join/lateral, CROSS join match
    un_src = pgd.unnest(id=[1, 2])
    assert "unnest" in render_from_source(SqlWriter(), un_src)
    assert (
        "ON true"
        in _wrapped_marker_join_sql(
            SqlWriter(), JoinSpec(kind=JoinKind.LEFT, target=Room), 0, "room"
        )[0]
    )
    assert _build_join_match_items(st, JoinKind.CROSS, "room", None, "room._cov_jr") == []
    # Select with empty-predicate join & lateral (on_items == [] & lat_items == []) + SetOp lateral
    empty_pred = Expr(BoolCombineNode(op="AND", items=()))
    j_empty_on = JoinSpec(kind=JoinKind.LEFT, target=Room, on_expr=empty_pred)
    q_const_j = Select(
        source=Dormitory,
        joins=(j_empty_on, JoinSpec(kind=JoinKind.CROSS, target=Region)),
        laterals=(
            LateralJoinSpec(
                kind=LateralJoinKind.INNER,
                source=LateralSource(
                    query=pgd.select(Region).union(pgd.select(Region)), alias_name="ls"
                ),
                on_expr=empty_pred,
            ),
        ),
    )
    assert prepare_coverage_probe(q_const_j) is not None

    # 6. _coverage_nullability: greatest, LikeNode, unknown node, INNER lateral/asof/knn,
    # empty GroupingSets, non-Select query, sourceless Select without explicit_columns
    ctx = NullContext(not_null_cols={"g": frozenset({"email"})}, default_table="g")
    assert is_non_null_expr(FuncNode(name="greatest", args=(LitNode(value=1),)), ctx) is True
    assert is_non_null_expr(lk, ctx) is True
    assert is_non_null_expr(SubqueryNode(payload=pgd.select(Region)), ctx) is False
    assert is_non_null_expr(object(), ctx) is False
    lat_in = LateralJoinSpec(
        kind=LateralJoinKind.INNER, source=LateralSource(query=pgd.select(Region), alias_name="l1")
    )
    q_inner_joins = Select(
        source=Dormitory,
        laterals=(lat_in,),
        asof_joins=(SimpleNamespace(kind=LateralJoinKind.INNER, target=Room),),
        knn_joins=(SimpleNamespace(kind=LateralJoinKind.INNER, target=Room),),
    )
    assert compute_join_nullified_tables(q_inner_joins) == frozenset()
    empty_gs = SimpleNamespace(kind=GroupByKind.GROUPING_SETS, sets=())
    assert not compute_grouping_nullified_cols(Select(source=Dormitory, group_by_items=(empty_gs,)))
    assert _infer_query_not_null_cols(object(), ctx, None) == frozenset()
    assert _infer_query_not_null_cols(Select(source=None), ctx, None) == frozenset()

    # 7. _coverage_safety: None, niladic FuncNode, LikeNode, volatile GROUP BY / WriteWithQuery
    assert check_probe_safety(None) == "no_ast"
    niladic = Expr(FuncNode(name="current_date", args=(), niladic=True))
    assert check_probe_safety(pgd.select(Guest).where(niladic == Guest.created_at)) is None
    assert check_probe_safety(pgd.select(Guest).where(Guest.email.like("%a%"))) is None
    assert (
        check_probe_safety(pgd.select(Guest).where(pgd.func.ts_debug(Guest.email) > 0))
        == "set_returning_expr:ts_debug"
    )
    assert check_probe_safety(pgd.select(Guest).group_by(pgd.func.random())) is not None
    m_vol = (
        pgd.merge(Guest)
        .using(Guest)
        .on(Guest.email)
        .when_matched_delete(where=pgd.func.random() > 0)
    )
    assert check_probe_safety(m_vol) is not None
    bad_wcte = pgd.cte("bw", pgd.select(Region).columns(Region.code).where(pgd.func.random() > 0))
    del_u = pgd.delete(Region).using(bad_wcte).where(Region.code == bad_wcte.col("code"))
    assert check_probe_safety(del_u) is not None
    w_del = pgd.with_(bad_wcte, query=pgd.delete(Region).where(Region.code == "X"))
    assert check_probe_safety(w_del) is not None
    _emit_query_probes(None, st, SqlWriter(), NullContext(), [], _render_subquery_cb)

    # 8. _coverage_subquery: sourceless Select, unqualified ColNode, SetOp subq payloads
    s_setop = pgd.select(Region).columns(Region.code).union(pgd.select(Region).columns(Region.code))
    assert not is_correlated_select(
        Select(source=None, where_preds=(Expr(ColNode(table=None, name="x")),))
    )
    s_cross = Select(
        source=Dormitory,
        joins=(JoinSpec(kind=JoinKind.CROSS, target=Region),),
        where_preds=(Expr(SubqueryNode(payload=s_setop)),),
    )
    assert not is_correlated_select(s_cross)
    sub_with_nested_setop = Select(
        source=Room,
        where_preds=(
            Room.dormitory_id == Dormitory.dormitory_id,
            Expr(SubqueryNode(payload=s_setop)) == "EU",
        ),
    )
    w_sub = SqlWriter(subquery_renderer=_render_subquery_cb)
    emit_correlated_select_probe(
        sub_with_nested_setop,
        outer_from="core.dormitory",
        outer_guard=None,
        state=st,
        writer=w_sub,
        ctx=NullContext(),
        parts=[],
        from_builder=lambda _s, _w: "ops.room",
    )

"""Unit tests for `Expr.to_ddl_sql()` compilation and `model` expr helpers."""

from datetime import UTC, datetime

import pytest

import pgdorm as pgd
from pgdorm.model import (
    ExprNode,
    OrderSpec,
    cast,
    coalesce,
    extract,
    func,
    greatest,
    least,
    lit,
    nullif,
    to_ddl_sql,
    to_policy_sql,
    tuple_,
)
from tests.test_support.dorm import DoorEvent, Dormitory, Guest, Room, SecurityShift


@pytest.mark.unit
def test_expr_to_ddl_sql_compiles_unqualified_predicates_and_literals() -> None:
    assert (DoorEvent.door_event_id >= 0).to_ddl_sql() == "door_event_id >= 0"
    assert (
        (DoorEvent.door_event_id >= 0) & SecurityShift.closed_at.is_null()
    ).to_ddl_sql() == "(door_event_id >= 0) AND (closed_at IS NULL)"
    assert (DoorEvent.badge_code == "o'hare").to_ddl_sql() == "badge_code = 'o''hare'"
    assert DoorEvent.granted.is_false().to_ddl_sql() == "granted IS FALSE"
    assert (
        DoorEvent.badge_code.in_any(["open", "closed"]).to_ddl_sql()
        == "badge_code = ANY (ARRAY['open', 'closed']::TEXT[])"
    )
    assert func("lower", DoorEvent.badge_code).to_ddl_sql() == "lower(badge_code)"
    assert (
        coalesce(SecurityShift.closed_at, lit(datetime(2025, 1, 1, tzinfo=UTC))).to_ddl_sql()
        == "coalesce(closed_at, '2025-01-01 00:00:00+00'::timestamptz)"
    )
    assert (
        extract(pgd.enums.ExtractField.YEAR, Dormitory.opened_on).to_ddl_sql()
        == "extract(YEAR FROM opened_on)"
    )
    assert cast(DoorEvent.door_event_id, str).to_ddl_sql() == "cast(door_event_id AS TEXT)"
    assert greatest(DoorEvent.door_event_id, 0).to_ddl_sql() == "greatest(door_event_id, 0)"
    assert least(DoorEvent.door_event_id, 10).to_ddl_sql() == "least(door_event_id, 10)"
    assert nullif(DoorEvent.badge_code, "").to_ddl_sql() == "nullif(badge_code, '')"
    assert (
        tuple_(DoorEvent.door_event_id, DoorEvent.badge_code).to_ddl_sql()
        == "(door_event_id, badge_code)"
    )
    # Negating a negative literal must parenthesize to avoid SQL `--` line comment syntax
    assert (-lit(-5)).to_ddl_sql() == "-(-5)"
    # Collate quotes unquoted collation names (preserving case) without double-quoting ICU tags
    assert DoorEvent.badge_code.collate("C").to_ddl_sql() == 'badge_code COLLATE "C"'
    assert (
        DoorEvent.badge_code.collate('"en-US-x-icu"').to_ddl_sql()
        == 'badge_code COLLATE "en-US-x-icu"'
    )
    assert (
        DoorEvent.badge_code.collate("pg_catalog.C").to_ddl_sql()
        == 'badge_code COLLATE "pg_catalog"."C"'
    )
    assert (
        DoorEvent.badge_code.collate('"pg_catalog"."C"').to_ddl_sql()
        == 'badge_code COLLATE "pg_catalog"."C"'
    )


@pytest.mark.unit
def test_expr_to_ddl_sql_rejects_non_ddl_constructs() -> None:
    with pytest.raises(ValueError, match="parameter slots"):
        (DoorEvent.door_event_id >= pgd.param("min_retries", int)).to_ddl_sql()
    with pytest.raises(ValueError, match="EXCLUDED"):
        (pgd.excluded(DoorEvent.door_event_id) >= 0).to_ddl_sql()
    with pytest.raises(ValueError, match="window and aggregate"):
        pgd.fn.row_number().over(order_by=[DoorEvent.door_event_id.asc()]).to_ddl_sql()
    with pytest.raises(ValueError, match="window and aggregate"):
        func(
            "my_custom_agg", DoorEvent.badge_code, order_by=DoorEvent.door_event_id.asc()
        ).to_ddl_sql()
    with pytest.raises(ValueError, match="NUL bytes"):
        (DoorEvent.badge_code == "bad\x00value").to_ddl_sql()


@pytest.mark.unit
def test_window_func_slot_binder_propagation_and_mixed_numeric_coercion() -> None:
    from decimal import Decimal

    from tests.test_support.dorm import Charge

    p_pt = pgd.param("pt", pgd.types.Point)
    p_ord = pgd.param("ord_pt", pgd.types.Point)
    # Window .over() propagates _slot_binders from both partition_by and order_by
    win_expr = pgd.fn.count().over(
        partition_by=pgd.func("point_eq", DoorEvent.door_event_id, p_pt),
        order_by=pgd.func("point_eq", DoorEvent.door_event_id, p_ord).asc(),
    )
    binder_names = {name for name, _ in win_expr._slot_binders}
    assert binder_names == {"pt", "ord_pt"}
    # build_func_expr propagates _slot_binders from order_by
    fn_ord = func(
        "string_agg",
        DoorEvent.badge_code,
        ",",
        order_by=pgd.func("point_eq", DoorEvent.door_event_id, p_ord).asc(),
    )
    assert {name for name, _ in fn_ord._slot_binders} == {"ord_pt"}
    # Mixed numeric coercion: numeric(p,s) + small int -> INTEGER, float8 == Decimal -> NUMERIC
    q_num = pgd.compile(pgd.select(Charge).columns(Charge.unit_price + 1))
    assert q_num.param_types == ("INTEGER",)
    q_flt_dec = pgd.compile(pgd.select(DoorEvent).where(DoorEvent.weight_kg == Decimal("12.5")))
    assert q_flt_dec.param_types == ("NUMERIC",)

    # Bounded string array contains() uses @> (not LIKE), and bytes/bytearray fail fast in window
    import importlib

    ops_m = importlib.import_module("pgdorm.model._expr._expr_ops")
    dom_m = importlib.import_module("pgdorm.model._expr._expr_domain")
    arr_expr = pgd.model.Expr(
        pgd.model.ColNode(table="t", name="tags", pg_type="varchar(32)[]"),
        pg_type="varchar(32)[]",
    )
    contains_arr = arr_expr.contains(["foo"])
    assert isinstance(contains_arr.node, pgd.model.BinaryOpNode)
    assert contains_arr.node.op == "@>"
    with pytest.raises(TypeError, match="expects a str substring"):
        ops_m.build_contains_node(
            arr_expr.node, ["foo"], lhs_pg_type="varchar(32)[]", case_sensitive=False
        )
    with pytest.raises(TypeError, match="got bytes"):
        pgd.fn.count().over(partition_by=b"")
    with pytest.raises(TypeError, match="got bytes"):
        dom_m._normalize_partition_by(b"abc")
    with pytest.raises(TypeError, match="got bytearray"):
        dom_m._normalize_partition_by(bytearray(b"a"))
    with pytest.raises(TypeError, match="got bytes"):
        pgd.fn.count().over(order_by=b"")
    with pytest.raises(TypeError, match="got bytearray"):
        dom_m._normalize_order_by(bytearray(b"a"))


@pytest.mark.unit
def test_schema_constraints_and_policies_retain_typed_expr_asts() -> None:
    chk = pgd.Check(Room.max_weight_kg > 0)
    assert isinstance(chk.expr, ExprNode)
    assert to_ddl_sql(chk.expr) == chk.expr_sql

    gen_expr = pgd.Generated(Guest.full_name, Guest.first_name)
    assert isinstance(gen_expr.expr, ExprNode)
    assert to_ddl_sql(gen_expr.expr) == gen_expr.expr_sql

    gen_fn = pgd.Generated(Guest.full_name, pgd.func("upper", Guest.first_name, returns=str))
    assert isinstance(gen_fn.expr, ExprNode)
    assert to_ddl_sql(gen_fn.expr) == gen_fn.expr_sql

    ex_with_where = pgd.Exclude((Room.number, "="), where=Room.max_weight_kg > 100)
    assert isinstance(ex_with_where.where_expr, ExprNode)
    assert to_ddl_sql(ex_with_where.where_expr) == ex_with_where.where_sql

    ex_plain = pgd.Exclude((Room.number, "="))
    assert ex_plain.where_expr is None

    pol_both = pgd.Policy(
        "room_guard",
        using=Room.max_weight_kg > 0,
        with_check=Room.max_weight_kg <= 10_000,
    )
    assert isinstance(pol_both.using_expr, ExprNode)
    assert isinstance(pol_both.with_check_expr, ExprNode)
    assert to_policy_sql(pol_both.using_expr) == pol_both.using_sql
    assert to_policy_sql(pol_both.with_check_expr) == pol_both.with_check_sql

    pol_using_only = pgd.Policy(
        "room_read", cmd=pgd.enums.PolicyCmd.SELECT, using=Room.max_weight_kg > 0
    )
    assert isinstance(pol_using_only.using_expr, ExprNode)
    assert pol_using_only.with_check_expr is None

    assert Guest.full_name.generated is not None
    assert isinstance(Guest.full_name.generated.expr, ExprNode)
    assert isinstance(Guest.full_name.generated.stored, bool)
    assert to_ddl_sql(Guest.full_name.generated.expr) == Guest.full_name.generated.expr_sql

    room_checks_with_ast = [c for c in Room.__pg_resolved_checks__ if c.expr is not None]
    assert room_checks_with_ast
    for resolved_chk in room_checks_with_ast:
        assert resolved_chk.expr is not None
        assert to_ddl_sql(resolved_chk.expr) == resolved_chk.expr_sql


def _all_subclasses(base: type[object]) -> set[type[object]]:
    out: set[type[object]] = set()
    for sub in base.__subclasses__():
        out.add(sub)
        out.update(_all_subclasses(sub))
    return out


@pytest.mark.unit
def test_expr_node_polymorphism_children_map_children_and_pg_type_exhaustive() -> None:
    import importlib

    ast_m = importlib.import_module("pgdorm.model._expr._ast")
    col = ast_m.ColNode(table="t", name="a", pg_type="int8")
    lit_n = ast_m.LitNode(value=1, pg_type="int4")
    esc = ast_m.LitNode(value="\\", pg_type="text")
    rep = ast_m.ColNode(table="t", name="b", pg_type="int8")

    samples: dict[type[object], tuple[ExprNode, tuple[ExprNode, ...], str | None]] = {
        ast_m.ColNode: (col, (), "int8"),
        ast_m.LitNode: (lit_n, (), "int4"),
        ast_m.ParamNode: (ast_m.ParamNode(name="p", pg_type="text"), (), "text"),
        ast_m.UnaryOpNode: (ast_m.UnaryOpNode(op="-", operand=col), (col,), None),
        ast_m.BinaryOpNode: (ast_m.BinaryOpNode(op="+", left=col, right=lit_n), (col, lit_n), None),
        ast_m.BoolCombineNode: (
            ast_m.BoolCombineNode(op="AND", items=(col, lit_n)),
            (col, lit_n),
            None,
        ),
        ast_m.CompareNode: (ast_m.CompareNode(op="=", left=col, right=lit_n), (col, lit_n), None),
        ast_m.InAnyNode: (ast_m.InAnyNode(left=col, right=lit_n), (col, lit_n), None),
        ast_m.BetweenNode: (
            ast_m.BetweenNode(expr=col, low=lit_n, high=esc),
            (col, lit_n, esc),
            None,
        ),
        ast_m.LikeNode: (
            ast_m.LikeNode(expr=col, pattern=lit_n, escape=esc),
            (col, lit_n, esc),
            None,
        ),
        ast_m.IsNullNode: (ast_m.IsNullNode(expr=col), (col,), None),
        ast_m.IsBoolNode: (ast_m.IsBoolNode(expr=col, value=True), (col,), None),
        ast_m.IsDistinctNode: (
            ast_m.IsDistinctNode(left=col, right=lit_n),
            (col, lit_n),
            None,
        ),
        ast_m.FuncNode: (
            ast_m.FuncNode(name="f", args=(col, lit_n), is_aggregate=True),
            (col, lit_n),
            None,
        ),
        ast_m.FilterNode: (ast_m.FilterNode(agg=col, predicate=lit_n), (col, lit_n), None),
        ast_m.WindowNode: (
            ast_m.WindowNode(expr=col, partition_by=(lit_n,)),
            (col, lit_n),
            None,
        ),
        ast_m.CastNode: (ast_m.CastNode(expr=col, pg_type="text"), (col,), "text"),
        ast_m.ExtractNode: (
            ast_m.ExtractNode(field=pgd.enums.ExtractField.YEAR, expr=col),
            (col,),
            None,
        ),
        ast_m.CaseNode: (
            ast_m.CaseNode(whens=((col, lit_n),), else_expr=esc),
            (col, lit_n, esc),
            None,
        ),
        ast_m.TupleNode: (ast_m.TupleNode(items=(col, lit_n)), (col, lit_n), None),
        ast_m.CollateNode: (ast_m.CollateNode(expr=col, collation="C"), (col,), None),
        ast_m.AtTimeZoneNode: (ast_m.AtTimeZoneNode(expr=col, tz=esc), (col, esc), None),
        ast_m.ExcludedNode: (ast_m.ExcludedNode(name="a", pg_type="int4"), (), "int4"),
        ast_m.OldNewNode: (ast_m.OldNewNode(qualifier="NEW", name="a", pg_type="text"), (), "text"),
        ast_m.CurrvalNode: (ast_m.CurrvalNode(schema=None, table="t", column="id"), (), None),
        ast_m.SubqueryNode: (ast_m.SubqueryNode(payload=None, pg_type="int8"), (), "int8"),
        ast_m.SubscriptNode: (
            ast_m.SubscriptNode(expr=col, index=lit_n, pg_type="int8"),
            (col, lit_n),
            "int8",
        ),
        ast_m.ExistsNode: (ast_m.ExistsNode(payload=None), (), None),
        ast_m.InSubqueryNode: (ast_m.InSubqueryNode(left=col, payload=None), (col,), None),
    }

    concrete_expr_nodes = {c for c in _all_subclasses(ExprNode) if c.__module__ == ast_m.__name__}
    assert set(samples) == concrete_expr_nodes

    for node, expected_children, expected_pg_type in samples.values():
        assert node.to_expr_node() is node
        assert node.children() == expected_children
        assert node.node_pg_type() == expected_pg_type
        rewritten = node.map_children(lambda _c: rep)
        if expected_children:
            assert all(c == rep for c in rewritten.children())
        else:
            assert rewritten is node

    # Optional-child None branches on LikeNode and CaseNode
    like_plain = ast_m.LikeNode(expr=col, pattern=lit_n)
    assert like_plain.children() == (col, lit_n)
    assert like_plain.map_children(lambda _c: rep).escape is None
    case_no_else = ast_m.CaseNode(whens=((col, lit_n),))
    assert case_no_else.children() == (col, lit_n)
    assert case_no_else.map_children(lambda _c: rep).else_expr is None

    # SupportsExprNode / ExprBase.to_expr_node parity
    expr = DoorEvent.door_event_id >= 0
    assert expr.to_expr_node() == expr.node
    assert ast_m.ExprNode().to_expr_node() == ast_m.ExprNode()
    assert ast_m.ExprNode().children() == ()
    assert ast_m.ExprNode().map_children(lambda _c: rep) == ast_m.ExprNode()
    assert ast_m.ExprNode().node_pg_type() is None


def _collect_field_expr_nodes(val: object, out: list[ExprNode]) -> None:
    if isinstance(val, ExprNode):
        out.append(val)
    elif isinstance(val, OrderSpec):
        out.append(val.expr.to_expr_node())
    elif isinstance(val, tuple):
        for item in val:
            _collect_field_expr_nodes(item, out)


@pytest.mark.unit
def test_expr_node_children_matches_all_dataclass_fields_and_walkers() -> None:
    """Compare `children()`/`map_children()` with dataclass fields for every ExprNode subclass."""
    import dataclasses
    import importlib

    ast_m = importlib.import_module("pgdorm.model._expr._ast")
    cov_expr = importlib.import_module("pgdorm.query._compile._coverage_expr")
    cov_safety = importlib.import_module("pgdorm.query._compile._coverage_safety")

    c1 = ast_m.ColNode(table="t", name="a")
    c2 = ast_m.ColNode(table="t", name="b")
    c3 = ast_m.ColNode(table="t", name="c")
    c4 = ast_m.ColNode(table="t", name="d")
    rep = ast_m.ColNode(table="t", name="rewritten")
    os1 = ast_m.OrderSpec(expr=c3, descending=True)
    os2 = ast_m.OrderSpec(expr=c4, nulls_last=True)

    full_samples: dict[type[ExprNode], ExprNode] = {
        ast_m.ColNode: c1,
        ast_m.LitNode: ast_m.LitNode(value=1, pg_type="int4"),
        ast_m.ParamNode: ast_m.ParamNode(name="p", pg_type="int4"),
        ast_m.UnaryOpNode: ast_m.UnaryOpNode(op="-", operand=c1),
        ast_m.BinaryOpNode: ast_m.BinaryOpNode(op="+", left=c1, right=c2),
        ast_m.BoolCombineNode: ast_m.BoolCombineNode(op="AND", items=(c1, c2)),
        ast_m.CompareNode: ast_m.CompareNode(op="=", left=c1, right=c2),
        ast_m.InAnyNode: ast_m.InAnyNode(left=c1, right=c2),
        ast_m.BetweenNode: ast_m.BetweenNode(expr=c1, low=c2, high=c3),
        ast_m.LikeNode: ast_m.LikeNode(expr=c1, pattern=c2, escape=c3),
        ast_m.IsNullNode: ast_m.IsNullNode(expr=c1),
        ast_m.IsBoolNode: ast_m.IsBoolNode(expr=c1, value=True),
        ast_m.IsDistinctNode: ast_m.IsDistinctNode(left=c1, right=c2),
        ast_m.FuncNode: ast_m.FuncNode(
            name="f",
            args=(c1,),
            named_args=(("k", c2),),
            order_by=(os1,),
            within_group=(os2,),
        ),
        ast_m.SubscriptNode: ast_m.SubscriptNode(expr=c1, index=c2, upper=c3, is_slice=True),
        ast_m.FilterNode: ast_m.FilterNode(agg=c1, predicate=c2),
        ast_m.WindowNode: ast_m.WindowNode(expr=c1, partition_by=(c2,), order_by=(os1,)),
        ast_m.CastNode: ast_m.CastNode(expr=c1, pg_type="text"),
        ast_m.ExtractNode: ast_m.ExtractNode(field=pgd.enums.ExtractField.YEAR, expr=c1),
        ast_m.CaseNode: ast_m.CaseNode(whens=((c1, c2),), else_expr=c3),
        ast_m.TupleNode: ast_m.TupleNode(items=(c1, c2)),
        ast_m.CollateNode: ast_m.CollateNode(expr=c1, collation="C"),
        ast_m.AtTimeZoneNode: ast_m.AtTimeZoneNode(expr=c1, tz=c2),
        ast_m.ExcludedNode: ast_m.ExcludedNode(name="a"),
        ast_m.OldNewNode: ast_m.OldNewNode(qualifier="NEW", name="a"),
        ast_m.CurrvalNode: ast_m.CurrvalNode(schema=None, table="t", column="id"),
        ast_m.SubqueryNode: ast_m.SubqueryNode(payload=None),
        ast_m.ExistsNode: ast_m.ExistsNode(payload=None),
        ast_m.InSubqueryNode: ast_m.InSubqueryNode(left=c1, payload=None),
    }
    concrete = {c for c in _all_subclasses(ExprNode) if c.__module__ == ast_m.__name__}
    assert set(full_samples) == concrete

    for cls, node in full_samples.items():
        field_nodes: list[ExprNode] = []
        for f in dataclasses.fields(cls):
            _collect_field_expr_nodes(getattr(node, f.name), field_nodes)
        assert list(node.children()) == field_nodes, f"{cls.__name__}.children() omitted a field"
        rewritten = node.map_children(lambda _c: rep)
        rewritten_nodes: list[ExprNode] = []
        for f in dataclasses.fields(cls):
            _collect_field_expr_nodes(getattr(rewritten, f.name), rewritten_nodes)
        assert rewritten_nodes == [rep] * len(field_nodes)

    # FuncNode.order_by, FuncNode.within_group, and WindowNode.order_by are visible to all walkers.
    nextval_expr = pgd.func("nextval", "seq_x", returns=int)
    agg_with_ob = pgd.fn.array_agg(DoorEvent.door_event_id, order_by=[nextval_expr.asc()])
    assert any(
        isinstance(ch, ast_m.FuncNode) and ch.name == "nextval"
        for ch in agg_with_ob.to_expr_node().children()
    )
    assert (
        cov_safety.check_probe_safety(pgd.select(DoorEvent).columns(agg_with_ob))
        == "volatile_function:nextval"
    )

    sub_q = (
        pgd.select(DoorEvent)
        .columns(DoorEvent.door_event_id)
        .limit(1, allow_unordered=True, reason="test")
    )
    sub_expr = pgd.subquery(sub_q)
    win_with_subq = pgd.fn.row_number().over(order_by=sub_expr.asc())
    found_subqs: list[ExprNode] = []
    cov_expr.collect_subquery_nodes(win_with_subq.to_expr_node(), found_subqs)
    assert len(found_subqs) == 1

    win_ob = pgd.fn.row_number().over(order_by=DoorEvent.door_event_id.asc()).asc()
    agg_with_win_ob = pgd.fn.array_agg(DoorEvent.door_event_id, order_by=[win_ob])
    assert cov_expr.contains_aggregate_or_window(agg_with_win_ob.to_expr_node()) == (True, True)

    subst = cov_expr.substitute_col_exprs(full_samples[ast_m.FuncNode], {"c": rep, "d": rep})
    assert isinstance(subst, ast_m.FuncNode)
    assert subst.order_by[0].expr == rep
    assert subst.within_group[0].expr == rep


@pytest.mark.unit
def test_table_constraint_dispatch_tables_and_singledispatch_mro() -> None:
    import importlib
    from datetime import date
    from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface

    resolve_m = importlib.import_module("pgdorm.model._rules._resolve")
    sti_m = importlib.import_module("pgdorm.model._schema._sti")
    lit_m = importlib.import_module("pgdorm.model._expr._lit_fmt")
    def_m = importlib.import_module("pgdorm.model._expr._defaults")

    all_constraints = {
        c for c in _all_subclasses(pgd.TableConstraint) if c.__module__.startswith("pgdorm.model.")
    }
    assert set(resolve_m._CONSTRAINT_RESOLVERS) == all_constraints
    assert (
        set(sti_m._VARIANT_CONSTRAINT_HANDLERS) | sti_m._FORBIDDEN_STI_CONSTRAINTS
        == all_constraints
    )
    assert not (set(sti_m._VARIANT_CONSTRAINT_HANDLERS) & sti_m._FORBIDDEN_STI_CONSTRAINTS)

    # @singledispatch MRO trap proofs: bool < int, datetime < date, IPInterface < IPAddress
    assert lit_m.format_lit_node(pgd.model.LitNode(value=True, pg_type="bool")) == "TRUE"
    assert lit_m.format_lit_node(pgd.model.LitNode(value=1, pg_type="int4")) == "1"
    assert (
        lit_m.format_lit_node(pgd.model.LitNode(value=datetime(2026, 1, 2, 3, 4, tzinfo=UTC)))
        == "'2026-01-02 03:04:00+00'::timestamptz"
    )
    assert lit_m.format_lit_node(pgd.model.LitNode(value=date(2026, 1, 2))) == "'2026-01-02'::date"
    assert (
        lit_m.format_lit_node(pgd.model.LitNode(value=IPv4Interface("10.0.0.1/24")))
        == "'10.0.0.1/24'::inet"
    )
    assert (
        lit_m.format_lit_node(pgd.model.LitNode(value=IPv4Address("10.0.0.1")))
        == "'10.0.0.1/32'::inet"
    )
    assert (
        lit_m.format_lit_node(pgd.model.LitNode(value=IPv6Interface("::1/64"))) == "'::1/64'::inet"
    )
    assert lit_m.format_lit_node(pgd.model.LitNode(value=IPv6Address("::1"))) == "'::1/128'::inet"

    # scalar_default_sql & finalize_field_defaults fallbacks for non-SQL-literal values
    assert def_m.scalar_default_sql(True, "bool") == "true"
    assert def_m.scalar_default_sql(1, "int4") == "1"
    assert def_m.scalar_default_sql(object(), "text") is None
    assert def_m.scalar_default_sql([1], "int4[]") is None
    assert def_m.scalar_default_sql([], "text") is None
    raw_spec = def_m._FieldSpec(default=object())
    assert def_m.finalize_field_defaults(raw_spec, "text") is raw_spec


@pytest.mark.unit
def test_ddl_and_dml_same_precedence_parentheses_and_at_time_zone() -> None:
    # 1. Regex with concatenated RHS (`s ~ (a || b)`) in both DDL and DML
    rx = Guest.email.regex(Guest.first_name.concat(Guest.last_name))
    assert to_ddl_sql(rx.node) == "email ~ (first_name || last_name)"
    assert "email ~ (first_name || last_name)" in pgd.compile(pgd.select(Guest).where(rx)).sql

    # 2. ltree `<@` with concatenated RHS (`path <@ (p1 || p1)`) in both DDL and DML
    lt_path = pgd.cast(Guest.first_name, "ltree", returns=str)
    lt_p1 = pgd.cast(Guest.last_name, "ltree", returns=str)
    lt = lt_path.ltree_descendant_of(lt_p1.ltree_concat(lt_p1))
    assert " <@ (cast(last_name AS ltree) || cast(last_name AS ltree))" in to_ddl_sql(lt.node)
    assert (
        " <@ (cast(last_name AS ltree) || cast(last_name AS ltree))"
        in pgd.compile(pgd.select(Guest).where(lt)).sql
    )

    # 3. AT TIME ZONE with concatenated zone & nested AT TIME ZONE
    tz = Guest.created_at.at_time_zone(Guest.first_name.concat(Guest.last_name))
    assert to_ddl_sql(tz.node) == "created_at AT TIME ZONE (first_name || last_name)"
    chained_tz = tz.at_time_zone("UTC")
    assert to_ddl_sql(chained_tz.node) == (
        "(created_at AT TIME ZONE (first_name || last_name)) AT TIME ZONE 'UTC'"
    )

    # 4. Same-precedence operator on RHS of `||` (`prefix || (a ~ b)`)
    rhs_op = pgd.lit("pfx:").concat(Guest.first_name.op(pgd.InfixOp("||", returns=str), "sfx"))
    assert to_ddl_sql(rhs_op.node) == "'pfx:' || (first_name || 'sfx')"
    assert "|| (first_name || $2)" in pgd.compile(pgd.select(Guest).columns(rhs_op)).sql

    # 5. Same-precedence mixed operators keep left parentheses; associative `||` stays flat
    mixed_left = Guest.email.regex(Guest.first_name).op(
        pgd.InfixOp("||", returns=str), pgd.lit("x")
    )
    assert to_ddl_sql(mixed_left.node) == "(email ~ first_name) || 'x'"
    assert "(email ~ first_name) || $1" in pgd.compile(pgd.select(Guest).columns(mixed_left)).sql
    flat_concat = Guest.first_name.concat(Guest.last_name).concat(Guest.email)
    assert to_ddl_sql(flat_concat.node) == "first_name || last_name || email"

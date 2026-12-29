"""Live-PG and unit tests for expression cache reuse with list literals and OrderSpec."""

import pytest

import pgdorm as pgd
from pgdorm.model import LitNode, OrderSpec
from pgdorm.testing import TestDB, make_factory
from tests.test_support.dorm import Guest


@pytest.mark.unit
def test_lit_node_freezes_lists_and_rejects_unhashable_cached_expr() -> None:
    node = LitNode(value=[[1, 2], [3]], pg_type="int4[][]")
    assert node.value == ((1, 2), (3,))
    assert hash(node) == hash(LitNode(value=((1, 2), (3,)), pg_type="int4[][]"))

    # OrderSpec compares and hashes by ExprNode without invoking Expr.__bool__.
    s1 = OrderSpec(expr=Guest.guest_id + 1, descending=True)
    s2 = OrderSpec(expr=Guest.guest_id + 1, descending=True)
    assert s1 == s2
    assert hash(s1) == hash(s2)

    # Unhashable literal values (e.g. dict) fail cleanly in cached GROUP BY instead of re-rendering.
    unhashable_expr = pgd.func("coalesce", pgd.lit({"k": 1}, pg_type="jsonb"), pgd.lit("{}"))
    with pytest.raises(pgd.errors.QueryBuildError, match="unhashable literal"):
        pgd.compile(
            pgd.select(Guest)
            .columns(unhashable_expr, pgd.fn.count())
            .group_by(unhashable_expr)
        )


@pytest.mark.integration
@pytest.mark.pg(">=18")
async def test_group_by_order_by_distinct_on_reuse_in_any_ne_all_and_lit_list(
    dorm_db: TestDB,
) -> None:
    await make_factory(Guest).create_many(
        dorm_db,
        [
            {"first_name": "Ada", "peanut_points": 10},
            {"first_name": "Ada", "peanut_points": 20},
            {"first_name": "Grace", "peanut_points": 30},
            {"first_name": "Linus", "peanut_points": 5},
            {"first_name": "Guido", "peanut_points": 15},
        ],
    )

    # 1. GROUP BY + ORDER BY with CASE + in_any([...]) ("top N and Others")
    top_bucket = pgd.case(
        (Guest.first_name.in_any(["Ada", "Grace"]), Guest.first_name),
        else_="Others",
    )
    q_top = (
        pgd.select(Guest)
        .columns(top_bucket, pgd.fn.count())
        .group_by(top_bucket)
        .order_by(top_bucket.asc())
    )
    compiled_top = pgd.compile(q_top)
    assert len(compiled_top.params) == 2
    assert "$3" not in compiled_top.sql
    assert await dorm_db.all(q_top) == [("Ada", 2), ("Grace", 1), ("Others", 2)]

    # 2. GROUP BY + ORDER BY with CASE + ne_all([...])
    other_bucket = pgd.case(
        (Guest.first_name.ne_all(["Ada", "Grace"]), "Other"),
        else_=Guest.first_name,
    )
    q_ne = (
        pgd.select(Guest)
        .columns(other_bucket, pgd.fn.count())
        .group_by(other_bucket)
        .order_by(other_bucket.asc())
    )
    compiled_ne = pgd.compile(q_ne)
    assert len(compiled_ne.params) == 2
    assert "$3" not in compiled_ne.sql
    assert await dorm_db.all(q_ne) == [("Ada", 2), ("Grace", 1), ("Other", 2)]

    # 3. GROUP BY + ORDER BY with literal list via pgd.lit([...])
    pos_expr = pgd.func(
        "coalesce",
        pgd.func("array_position", pgd.lit(["Ada", "Grace"]), Guest.first_name),
        99,
    )
    q_lit = (
        pgd.select(Guest)
        .columns(pos_expr, pgd.fn.count())
        .group_by(pos_expr)
        .order_by(pos_expr.asc())
    )
    compiled_lit = pgd.compile(q_lit)
    assert len(compiled_lit.params) == 2
    assert "$3" not in compiled_lit.sql
    assert await dorm_db.all(q_lit) == [(1, 2), (2, 1), (99, 2)]

    # 4. DISTINCT ON + ORDER BY with in_any([...]) + CASE
    q_distinct = (
        pgd.select(Guest)
        .distinct(top_bucket)
        .columns(Guest.first_name, Guest.peanut_points)
        .order_by(top_bucket.asc(), Guest.peanut_points.desc())
    )
    compiled_dist = pgd.compile(q_distinct)
    assert len(compiled_dist.params) == 2
    assert "$3" not in compiled_dist.sql
    assert await dorm_db.all(q_distinct) == [("Ada", 20), ("Grace", 30), ("Guido", 15)]

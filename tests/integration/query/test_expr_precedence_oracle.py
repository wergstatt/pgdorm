"""Live PostgreSQL 18/19 precedence oracle comparing DDL & DML renderers via `pg_get_viewdef`."""

import importlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import LiteralString, cast

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from psycopg import sql as psy_sql

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.model import (
    AtTimeZoneNode,
    BetweenNode,
    BinaryOpNode,
    BoolCombineNode,
    CastNode,
    CollateNode,
    ColNode,
    CompareNode,
    EncodedJsonBytes,
    ExprBase,
    ExprNode,
    FuncNode,
    IsBoolNode,
    IsDistinctNode,
    IsNullNode,
    LikeNode,
    LitNode,
    UnaryOpNode,
    to_ddl_sql,
)
from pgdorm.testing import TestDB
from tests.test_support.dorm import Guest, Room
from tests.test_support.model_fixtures import ClickPayload, MemberProfile, ProfilePrefs

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]

_POW_OP = pgd.InfixOp("^", returns=float)
_ARR_CAT_OP = pgd.InfixOp("||", returns=list)


def _format_lit_oracle(val: object) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, EncodedJsonBytes):
        escaped = val.decode("utf-8").replace("'", "''")
        return f"'{escaped}'::jsonb"
    if isinstance(val, list):
        items = ", ".join(_format_lit_oracle(x) for x in val)
        return f"ARRAY[{items}]"
    escaped = str(val).replace("'", "''")
    return f"'{escaped}'"


def _paren_bool_combine(node: BoolCombineNode) -> str:
    parts = [_render_fully_parenthesized(it) for it in node.items]
    out = parts[0]
    for p in parts[1:]:
        out = f"({out} {node.op} {p})"
    return out


def _paren_unary(node: UnaryOpNode) -> str:
    inner = _render_fully_parenthesized(node.operand)
    return f"(NOT ({inner}))" if node.op.upper() == "NOT" else f"(-({inner}))"


def _paren_like(node: LikeNode) -> str:
    kw = ("NOT " if node.negated else "") + ("ILIKE" if node.ilike else "LIKE")
    e = _render_fully_parenthesized(node.expr)
    pat = _render_fully_parenthesized(node.pattern)
    esc = f" ESCAPE {_render_fully_parenthesized(node.escape)}" if node.escape is not None else ""
    return f"({e} {kw} {pat}{esc})"


_ORACLE_DISPATCH: dict[type[ExprNode], Callable[..., str]] = {
    ColNode: lambda n: f'"{n.name}"',
    LitNode: lambda n: _format_lit_oracle(n.value),
    BinaryOpNode: lambda n: (
        f"({_render_fully_parenthesized(n.left)} {n.op} {_render_fully_parenthesized(n.right)})"
    ),
    CompareNode: lambda n: (
        f"({_render_fully_parenthesized(n.left)} "
        f"{'<>' if n.op == '!=' else n.op} "
        f"{_render_fully_parenthesized(n.right)})"
    ),
    BoolCombineNode: _paren_bool_combine,
    UnaryOpNode: _paren_unary,
    BetweenNode: lambda n: (
        f"({_render_fully_parenthesized(n.expr)} "
        f"{'NOT BETWEEN' if n.negated else 'BETWEEN'} "
        f"{_render_fully_parenthesized(n.low)} AND {_render_fully_parenthesized(n.high)})"
    ),
    LikeNode: _paren_like,
    IsNullNode: lambda n: (
        f"({_render_fully_parenthesized(n.expr)} {'IS NOT NULL' if n.negated else 'IS NULL'})"
    ),
    IsBoolNode: lambda n: (
        f"({_render_fully_parenthesized(n.expr)} "
        f"{'IS NOT' if n.negated else 'IS'} {'TRUE' if n.value else 'FALSE'})"
    ),
    IsDistinctNode: lambda n: (
        f"({_render_fully_parenthesized(n.left)} "
        f"{'IS NOT DISTINCT FROM' if n.negated else 'IS DISTINCT FROM'} "
        f"{_render_fully_parenthesized(n.right)})"
    ),
    AtTimeZoneNode: lambda n: (
        f"({_render_fully_parenthesized(n.expr)} AT TIME ZONE {_render_fully_parenthesized(n.tz)})"
    ),
    CollateNode: lambda n: f'({_render_fully_parenthesized(n.expr)} COLLATE "{n.collation}")',
    CastNode: lambda n: (
        f"(cast({_render_fully_parenthesized(n.expr)} AS {n.pg_type.removeprefix('custom:')}))"
    ),
    FuncNode: lambda n: f"{n.name}({', '.join(_render_fully_parenthesized(a) for a in n.args)})",
}


def _render_fully_parenthesized(node: ExprNode) -> str:
    """Emit every compound AST node wrapped in explicit `(...)` as ground-truth parse tree."""
    fn = _ORACLE_DISPATCH.get(type(node))
    assert fn is not None, f"Unhandled node in oracle: {type(node).__name__}"
    return fn(node)


def _render_dml_inline(node: ExprNode) -> str:
    writer_cls = importlib.import_module("pgdorm.query._compile._writer").SqlWriter
    writer = writer_cls(inline_literals=True)
    return str(writer.render_expr(node))


async def _assert_viewdef_matches(
    conn: psycopg.AsyncConnection[tuple[object, ...]],
    table_ref: tuple[str, str],
    expr: ExprBase,
) -> None:
    node = expr.node
    oracle_sql = _render_fully_parenthesized(node)
    ddl_sql = to_ddl_sql(node)
    dml_sql = _render_dml_inline(node)

    schema_name, table_name = table_ref
    for label, candidate in (("ddl", ddl_sql), ("dml", dml_sql)):
        async with conn.cursor() as cur:
            await cur.execute("DROP VIEW IF EXISTS _v_oracle, _v_cand")
            await cur.execute(
                psy_sql.SQL("CREATE TEMP VIEW _v_oracle AS SELECT ")
                + psy_sql.SQL(cast("LiteralString", oracle_sql))
                + psy_sql.SQL(" AS v FROM {}.{}").format(
                    psy_sql.Identifier(schema_name), psy_sql.Identifier(table_name)
                )
            )
            await cur.execute(
                psy_sql.SQL("CREATE TEMP VIEW _v_cand AS SELECT ")
                + psy_sql.SQL(cast("LiteralString", candidate))
                + psy_sql.SQL(" AS v FROM {}.{}").format(
                    psy_sql.Identifier(schema_name), psy_sql.Identifier(table_name)
                )
            )
            await cur.execute(
                "SELECT pg_get_viewdef('_v_oracle'::regclass), pg_get_viewdef('_v_cand'::regclass)"
            )
            row = await cur.fetchone()
            assert row is not None
            assert row[1] == row[0], (
                f"[{label}] PG parsed candidate differently from oracle!\n"
                f"  candidate: {candidate}\n"
                f"  oracle:    {oracle_sql}\n"
                f"  cand def:  {row[1]}\n"
                f"  orac def:  {row[0]}"
            )


async def test_same_precedence_reproductions_ddl_and_dml_live(
    dorm_db: TestDB,
) -> None:
    # Enable ltree extension and create MemberProfile table in this test DB
    await pgdm.apply_ddl(
        dorm_db,
        pgdm.CreateExtension(name="ltree"),
        schema="public",
        online=False,
    )
    await dorm_db.create_all(MemberProfile)
    await dorm_db.insert(
        MemberProfile(prefs=ProfilePrefs(theme="light"), payload=ClickPayload(target="home"))
    )

    # 1. DDL & DML: regex with concatenated pattern (`s ~ (a || b)`)
    rx_expr = Guest.email.regex(Guest.first_name.concat(Guest.last_name))
    await pgdm.apply_ddl(
        dorm_db,
        pgdm.AddCheck(
            table="guest",
            check=pgdm.CheckSnapshot(name="ck_guest_rx_concat", expr_sql=to_ddl_sql(rx_expr.node)),
        ),
        schema="desk",
        online=False,
    )
    assert await dorm_db.all(pgd.select(Guest).where(rx_expr)) == []

    # 2. DML & DDL: ltree `<@` with right-hand `||` (`path <@ (p1 || p1)`)
    lt_path = pgd.cast(Guest.first_name, "ltree", returns=str)
    lt_p1 = pgd.cast(Guest.last_name, "ltree", returns=str)
    lt_expr = lt_path.ltree_descendant_of(lt_p1.ltree_concat(lt_p1))
    assert await dorm_db.all(pgd.select(Guest).where(lt_expr)) == []

    # 3. DDL & DML: AT TIME ZONE with concatenated zone (`ts AT TIME ZONE (a || b)`)
    tz_expr = Guest.created_at.at_time_zone(pgd.lit("U").concat(pgd.lit("TC")))
    tz_ddl = to_ddl_sql(tz_expr.node)
    assert "AT TIME ZONE ('U' || 'TC')" in tz_ddl
    got_ts = await dorm_db.scalar(
        pgd.select_expr(
            pgd.lit(datetime(2026, 5, 1, 12, 0, tzinfo=UTC)).at_time_zone(
                pgd.lit("U").concat(pgd.lit("TC"))
            )
        )
    )
    assert isinstance(got_ts, datetime)
    assert got_ts.tzinfo is None

    # 4. DDL & DML: prefix || (data ->> 'a') <> 'x'
    json_expr = pgd.lit("pfx:").concat(MemberProfile.prefs.json_text("theme")) != "x"
    await pgdm.apply_ddl(
        dorm_db,
        pgdm.AddCheck(
            table="member_profile",
            check=pgdm.CheckSnapshot(
                name="ck_profile_json_concat", expr_sql=to_ddl_sql(json_expr.node)
            ),
        ),
        schema="ext",
        online=False,
    )
    assert len(await dorm_db.all(pgd.select(MemberProfile).where(json_expr))) == 1

    async with await psycopg.AsyncConnection.connect(dorm_db.dsn, autocommit=True) as conn:
        await _assert_viewdef_matches(conn, ("desk", "guest"), rx_expr)
        await _assert_viewdef_matches(conn, ("desk", "guest"), lt_expr)
        await _assert_viewdef_matches(conn, ("desk", "guest"), tz_expr)
        await _assert_viewdef_matches(conn, ("ext", "member_profile"), json_expr)


def _num_expr_st() -> st.SearchStrategy[ExprBase]:
    leaves = st.sampled_from([Guest.guest_id, Guest.peanut_points, pgd.lit(2), pgd.lit(3)])

    def _extend(children: st.SearchStrategy[ExprBase]) -> st.SearchStrategy[ExprBase]:
        return st.one_of(
            st.builds(lambda a, b: a + b, children, children),
            st.builds(lambda a, b: a - b, children, children),
            st.builds(lambda a, b: a * b, children, children),
            st.builds(lambda a: a / pgd.lit(2), children),
            st.builds(lambda a: -a, children),
            st.builds(
                lambda a, b: pgd.cast(a, float).op(_POW_OP, pgd.cast(b, float)),
                children,
                children,
            ),
        )

    return st.recursive(leaves, _extend, max_leaves=5)


def _str_expr_st() -> st.SearchStrategy[pgd.Expr[str]]:
    leaves: st.SearchStrategy[pgd.Expr[str]] = st.sampled_from(
        [Guest.email, Guest.first_name, Guest.last_name, pgd.lit("x")]
    )

    def _extend(children: st.SearchStrategy[pgd.Expr[str]]) -> st.SearchStrategy[pgd.Expr[str]]:
        return st.one_of(
            st.builds(lambda a, b: a.concat(b), children, children),
            st.builds(lambda a: a.collate("C"), children),
        )

    return st.recursive(leaves, _extend, max_leaves=4)


def _bool_expr_st() -> st.SearchStrategy[ExprBase]:
    str_s = _str_expr_st()
    atom = st.one_of(
        st.builds(lambda a, b: a.regex(b), str_s, str_s),
        st.builds(lambda a, b: a.iregex(b), str_s, str_s),
        st.builds(lambda a, b: a.not_regex(b), str_s, str_s),
        st.builds(lambda a, b: a.not_iregex(b), str_s, str_s),
        st.builds(lambda a, b: a.like(b), str_s, str_s),
        st.builds(lambda a, b: a.ilike(b), str_s, str_s),
        st.builds(lambda a, b: a == b, str_s, str_s),
        st.builds(lambda a, b: a != b, str_s, str_s),
        st.builds(lambda a, b: a.is_distinct_from(b), str_s, str_s),
        st.builds(lambda a: a.is_null(), str_s),
        st.builds(
            lambda a, b, c: pgd.cast(a, "ltree", returns=str).ltree_descendant_of(
                pgd.cast(b, "ltree", returns=str).ltree_concat(pgd.cast(c, "ltree", returns=str))
            ),
            str_s,
            str_s,
            str_s,
        ),
        st.builds(
            lambda a, b: pgd.fn.tsvector_concat(
                pgd.fn.to_tsvector("simple", a), pgd.fn.to_tsvector("simple", b)
            ).ts_match(pgd.fn.plainto_tsquery("simple", a)),
            str_s,
            str_s,
        ),
    )

    def _extend(children: st.SearchStrategy[ExprBase]) -> st.SearchStrategy[ExprBase]:
        return st.one_of(
            st.builds(lambda a, b: a & b, children, children),
            st.builds(lambda a, b: a | b, children, children),
            st.builds(lambda a: ~a, children),
            st.builds(lambda a: a.is_true(), children),
            st.builds(lambda a, b: a == b, children, children),
        )

    return st.recursive(atom, _extend, max_leaves=4)


async def test_hypothesis_precedence_matches_pg_viewdef_for_ddl_and_dml(
    dorm_db: TestDB,
) -> None:
    await pgdm.apply_ddl(
        dorm_db,
        pgdm.CreateExtension(name="ltree"),
        schema="public",
        online=False,
    )
    await dorm_db.create_all(MemberProfile)

    # Collect generated expressions synchronously with Hypothesis, then verify all in live PG.
    num_cases: list[ExprBase] = []
    bool_cases: list[ExprBase] = []
    tz_cases: list[ExprBase] = []

    @settings(max_examples=35, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(_num_expr_st())
    def _gen_num(e: ExprBase) -> None:
        num_cases.append(e)

    @settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(_bool_expr_st())
    def _gen_bool(e: ExprBase) -> None:
        bool_cases.append(e)

    @settings(max_examples=20, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(_str_expr_st())
    def _gen_tz(z: pgd.Expr[str]) -> None:
        tz_cases.append(Guest.created_at.at_time_zone(z))

    _gen_num()
    _gen_bool()
    _gen_tz()

    # Also test array (both array_cat and || InfixOp) + json + unary/pow + between combinations.
    arr_cases: list[ExprBase] = [
        Room.amenities.contains(Room.amenities.array_cat(Room.amenities)),
        Room.amenities.contained_by(Room.amenities.array_cat(Room.amenities)),
        Room.amenities.overlaps(Room.amenities.array_cat(Room.amenities)),
        Room.amenities.contains(Room.amenities.op(_ARR_CAT_OP, Room.amenities)),
        Room.amenities.contained_by(Room.amenities.op(_ARR_CAT_OP, Room.amenities)),
        Room.amenities.overlaps(Room.amenities.op(_ARR_CAT_OP, Room.amenities)),
        Room.amenities.op(_ARR_CAT_OP, Room.amenities).contains(
            Room.amenities.op(_ARR_CAT_OP, Room.amenities)
        ),
    ]
    json_cases: list[ExprBase] = [
        pgd.lit("pfx:").concat(MemberProfile.prefs.json_text("theme")),
        MemberProfile.prefs.json_get("a").json_text("b").concat("sfx"),
        MemberProfile.prefs.json_contains(MemberProfile.prefs)
        & MemberProfile.prefs.json_has_key("a"),
    ]
    edge_num_cases: list[ExprBase] = [
        -(pgd.cast(Guest.guest_id, float).op(_POW_OP, pgd.cast(Guest.peanut_points, float))),
        (-pgd.cast(Guest.guest_id, float)).op(_POW_OP, pgd.cast(Guest.peanut_points, float)),
        Guest.peanut_points.between(1, 10) == True,  # noqa: E712
        Guest.created_at.at_time_zone(Guest.first_name.concat(Guest.last_name)).at_time_zone(
            Guest.email.concat("Z")
        ),
    ]

    room_schema = Room.__pg_meta__.schema or "public"
    async with await psycopg.AsyncConnection.connect(dorm_db.dsn, autocommit=True) as conn:
        for e in (*num_cases, *edge_num_cases):
            await _assert_viewdef_matches(conn, ("desk", "guest"), e)
        for e in bool_cases:
            await _assert_viewdef_matches(conn, ("desk", "guest"), e)
        for e in tz_cases:
            await _assert_viewdef_matches(conn, ("desk", "guest"), e)
        for e in arr_cases:
            await _assert_viewdef_matches(conn, (room_schema, "room"), e)
        for e in json_cases:
            await _assert_viewdef_matches(conn, ("ext", "member_profile"), e)

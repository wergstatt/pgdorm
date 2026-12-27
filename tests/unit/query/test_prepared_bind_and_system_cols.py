"""Unit tests for `PreparedQuery.bind()` slot binders and `SYSTEM_XID_COLS` qualification."""

from typing import cast

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.model import Box, Point
from tests.test_support.dorm import Dormitory, Email, Guest, Region
from tests.test_support.model_fixtures import AuditTag, ClickPayload, MemberProfile, ProfilePrefs


def test_prepared_select_propagates_type_decorator_and_jsonb_binders() -> None:
    pq_typed = pgd.prepare(pgd.select(Guest).where(Guest.email == pgd.param("e", Email)))
    assert pgd.compile(pq_typed).is_template is True
    bound_typed = pq_typed.bind(e="ALICE@HERD.ORG")
    assert bound_typed._cov_stmt is not None
    assert bound_typed._cov_def_callsite is not None
    bound_compiled = bound_typed._compile_bound(search_path=None)
    assert bound_compiled.is_template is False
    assert bound_compiled.params == ("alice@herd.org",)

    pq_str = pgd.prepare(pgd.select(Guest).where(Guest.email == pgd.param("e", str)))
    assert pq_str.bind("BOB@HERD.ORG")._compile_bound(search_path=None).params == ("bob@herd.org",)

    pq_untyped = pgd.prepare(pgd.select(Guest).where(Guest.email == pgt.UntypedParamRef(name="e")))
    assert pq_untyped.bind(e="CAROL@HERD.ORG")._compile_bound(search_path=None).params == (
        "carol@herd.org",
    )

    pq_fn = pgd.prepare(lambda e: pgd.select(Guest).where(Guest.email == e))
    assert pq_fn.bind("DAVE@HERD.ORG")._compile_bound(search_path=None).params == ("dave@herd.org",)

    # in_any with untyped, list[str], list[Email], and typed param on non-decorated column
    pq_in_str = pgd.prepare(pgd.select(Guest).where(Guest.email.in_any(pgd.param("es", list[str]))))
    assert pq_in_str.bind(es=["ALICE@HERD.ORG", "BOB@HERD.ORG"])._compile_bound(
        search_path=None
    ).params == (["alice@herd.org", "bob@herd.org"],)

    pq_in_email = pgd.prepare(
        pgd.select(Guest).where(Guest.email.in_any(pgd.param("es", list[Email])))
    )
    assert pq_in_email.bind(["A@B.C", None])._compile_bound(search_path=None).params == (
        ["a@b.c", None],
    )

    pq_in_plain = pgd.prepare(
        pgd.select(Guest).where(Guest.first_name.in_any(pgd.param("es", list[Email])))
    )
    assert pq_in_plain.bind(["UP@HERD.ORG"])._compile_bound(search_path=None).params == (
        ["up@herd.org"],
    )

    # between, aggregate filter + alias, coalesce, case, tuple_, and nested EXISTS subquery
    pq_between = pgd.prepare(
        pgd.select(Guest).where(Guest.email.between(pgd.param("lo", str), pgd.param("hi", str)))
    )
    assert pq_between.bind(lo="A@HERD.ORG", hi="Z@HERD.ORG")._compile_bound(
        search_path=None
    ).params == ("a@herd.org", "z@herd.org")

    pq_agg = pgd.prepare(
        pgd.select(Guest).columns(
            pgd.count().filter(Guest.email == pgd.param("e", str)).alias("cnt")
        )
    )
    assert pq_agg.bind(e="FILT@HERD.ORG")._compile_bound(search_path=None).params == (
        "filt@herd.org",
    )

    pq_sub = pgd.prepare(
        pgd.select(Region).where(
            pgd.exists(pgd.select(Guest).where(Guest.email == pgd.param("e", str)))
            .alias("has_g")
            .is_true()
        )
    )
    assert pq_sub.bind(e="SUB@HERD.ORG")._compile_bound(search_path=None).params[0] == (
        "sub@herd.org"
    )

    pq_func = pgd.prepare(
        pgd.select(Guest).columns(
            pgd.coalesce(Guest.email, pgd.param("fallback", Email)).alias("eff"),
            pgd.case((Guest.marketing_opt_in, Guest.email), else_=pgd.param("alt", Email)).alias(
                "alt_e"
            ),
        )
    )
    assert pq_func.bind(fallback="F@HERD.ORG", alt="A@HERD.ORG")._compile_bound(
        search_path=None
    ).params == ("f@herd.org", "a@herd.org")

    # tuple_() with ParamRef operands (scalar, TypeDecorator, mixed Col/Expr/ParamRef, subquery)
    rhs_tuple = pgd.tuple_(pgd.param("a", int), pgd.param("b", Email))
    assert rhs_tuple._tuple_types == ("int8", "text")
    pq_tuple = pgd.prepare(
        pgd.select(Guest).where(pgd.tuple_(Guest.guest_id, Guest.email) > rhs_tuple)
    )
    bound_tuple = pq_tuple.bind(a=42, b="KOFI@HERD.ORG")._compile_bound(search_path=None)
    assert bound_tuple.params == (42, "kofi@herd.org")
    assert bound_tuple.param_types == ("BIGINT", "TEXT")
    assert "(guest_id, email) > ($1, $2)" in bound_tuple.sql

    untyped_expr_tuple = pgd.tuple_(pgd.func("abs", Guest.guest_id), pgd.param("n", int))
    assert untyped_expr_tuple._tuple_types == ("text", "int8")
    pq_tuple_sub = pgd.prepare(
        pgd.select(Region).where(
            pgd.tuple_(
                pgd.exists(pgd.select(Guest).where(Guest.email == pgd.param("e", Email))),
                pgd.param("flag", bool),
            )
            == pgd.tuple_(pgd.lit(True), pgd.lit(True))
        )
    )
    bound_tuple_sub = pq_tuple_sub.bind(e="SUB@HERD.ORG", flag=True)._compile_bound(
        search_path="ops"
    )
    assert bound_tuple_sub.params == ("sub@herd.org", True, True, True)
    with pytest.raises(TypeError, match="requires an explicit Python or PG type"):
        pgd.tuple_(pgt.UntypedParamRef(name="a"), pgd.param("b", str))

    # Duplicate ParamRef DAG reuse + missing binding key leaves Rust missing-param error intact
    shared_p = pgd.param("e", Email)
    pq_dup = pgd.prepare(
        pgd.select(Guest).where((Guest.email == shared_p) | (Guest.first_name == shared_p))
    )
    assert pq_dup.bind(e="DUP@HERD.ORG")._compile_bound(search_path=None).params == (
        "dup@herd.org",
        "dup@herd.org",
    )
    with pytest.raises((ValueError, KeyError)):
        pq_dup.bind()._compile_bound(search_path=None)

    # Standalone ParamRef inside pg.cast and explicit pg_type override with TypeDecorator
    pq_cast = pgd.prepare(
        pgd.select(Guest).columns(
            Guest.guest_id,
            pgd.cast(pgd.param("e", Email), str).alias("e_txt"),
        )
    )
    assert pq_cast.bind(e="PROJ@HERD.ORG")._compile_bound(search_path=None).params == (
        "proj@herd.org",
    )

    pq_explicit_pg = pgd.prepare(
        pgd.select_expr(pgd.func("upper", pgd.param("e", Email, pg_type="text")))
    )
    assert pq_explicit_pg.bind(e="UPPER@X.COM")._compile_bound(search_path=None).params == (
        "upper@x.com",
    )

    # OrderSpec (order_by), window over(partition_by/order_by), agg_order_by, and within_group
    pq_order = pgd.prepare(
        lambda e: pgd.select(Guest).order_by(pgd.case((Guest.email == e, 0), else_=1).asc())
    )
    assert pq_order.bind("UPPER@X.COM")._compile_bound(search_path=None).params == (
        "upper@x.com",
        0,
        1,
    )

    pq_over_single = pgd.prepare(
        lambda e: pgd.select(Guest).columns(
            pgd.count().over(partition_by=pgd.case((Guest.email == e, 1), else_=0)).alias("c")
        )
    )
    assert pq_over_single.bind("UPPER@X.COM")._compile_bound(search_path=None).params == (
        "upper@x.com",
        1,
        0,
    )

    pq_over_seq = pgd.prepare(
        lambda e1, e2: pgd.select(Guest).columns(
            pgd.count()
            .over(
                partition_by=[Guest.guest_id, pgd.case((Guest.email == e1, 1), else_=0)],
                order_by=[Guest.guest_id.asc(), pgd.case((Guest.email == e2, 0), else_=1).asc()],
            )
            .alias("c")
        )
    )
    assert pq_over_seq.bind("ONE@X.COM", "TWO@X.COM")._compile_bound(search_path=None).params == (
        "one@x.com",
        1,
        0,
        "two@x.com",
        0,
        1,
    )

    pq_agg_order = pgd.prepare(
        lambda e: pgd.select(Guest).columns(
            pgd.string_agg(
                Guest.first_name,
                ",",
                order_by=pgd.case((Guest.email == e, 1), else_=0).asc(),
            ).alias("names")
        )
    )
    assert pq_agg_order.bind("UPPER@X.COM")._compile_bound(search_path=None).params == (
        ",",
        "upper@x.com",
        1,
        0,
    )

    pq_within = pgd.prepare(
        lambda e: pgd.select(Guest).columns(
            pgd.func("percentile_disc", 0.5)
            .within_group(pgd.case((Guest.email == e, 1), else_=0).asc())
            .alias("p")
        )
    )
    assert pq_within.bind("UPPER@X.COM")._compile_bound(search_path=None).params == (
        0.5,
        "upper@x.com",
        1,
        0,
    )


def test_prepared_dml_jsonb_and_geom_binders() -> None:
    # UPDATE .set(kw=...) and .set(Col.to(...)) with TypeDecorator and plain columns
    pq_upd_kw = pgd.prepare(
        pgd.update(Guest)
        .set(email=pgd.param("e", str), first_name=pgd.param("fn", str))
        .where(Guest.guest_id == pgd.param("gid", int))
    )
    assert pq_upd_kw.bind(e="UPD@HERD.ORG", fn="Alice", gid=7)._compile_bound(
        search_path=None
    ).params == ("upd@herd.org", "Alice", 7)

    pq_upd_to = pgd.prepare(
        pgd.update(Guest)
        .set(Guest.email.to(pgd.param("e", Email)))
        .where(Guest.guest_id == pgd.param("gid", int))
    )
    assert pq_upd_to.bind(e="TO@HERD.ORG", gid=9)._compile_bound(search_path=None).params == (
        "to@herd.org",
        9,
    )

    # INSERT kwargs, INSERT lambda Model(...), and ON CONFLICT DO UPDATE
    pq_ins_kw = pgd.prepare(
        pgd.insert(Guest)
        .values(first_name=pgd.param("fn", str), last_name="Herd", email=pgd.param("e", str))
        .on_conflict_do_update(Guest.email, email=pgd.param("e2", str))
    )
    ins_kw_params = (
        pq_ins_kw.bind(fn="Ada", e="INS@HERD.ORG", e2="UPS@HERD.ORG")
        ._compile_bound(search_path=None)
        .params
    )
    assert "Ada" in ins_kw_params
    assert "ins@herd.org" in ins_kw_params
    assert "ups@herd.org" in ins_kw_params

    pq_ins_fn = pgd.prepare(
        lambda e, fn: pgd.insert(Guest).values(Guest(first_name=fn, last_name="Herd", email=e))
    )
    ins_fn_params = pq_ins_fn.bind("FN@HERD.ORG", "Ada")._compile_bound(search_path=None).params
    assert "Ada" in ins_fn_params
    assert "fn@herd.org" in ins_fn_params

    # JSONB: equality, json_contains (typed vs untyped), json_get (key NOT validated as BaseModel!)
    prefs = ProfilePrefs(theme="dark", tags=["vip"])
    audit = AuditTag(source="cli", score=3)
    pq_jsonb_sel = pgd.prepare(
        pgd.select(MemberProfile).where(
            (MemberProfile.prefs == pgd.param("p", ProfilePrefs))
            & (MemberProfile.prefs.json_text(pgd.param("k", str)) == "dark")
            & MemberProfile.prefs.json_contains(pgd.param("p_sub", ProfilePrefs))
            & MemberProfile.prefs.json_contains(pgt.UntypedParamRef(name="raw"))
        )
    )
    bound_jsonb = pq_jsonb_sel.bind(
        p=prefs, k="theme", p_sub=prefs, raw={"theme": "dark"}
    )._compile_bound(search_path=None)
    assert bound_jsonb.params == (
        {"theme": "dark", "alerts": True, "tags": ["vip"]},
        "theme",
        "dark",
        {"theme": "dark", "alerts": True, "tags": ["vip"]},
        {"theme": "dark"},
    )

    pq_jsonb_ins = pgd.prepare(
        pgd.insert(MemberProfile).values(
            MemberProfile(
                prefs=cast(ProfilePrefs, pgd.param("p", ProfilePrefs)),
                audit=cast(AuditTag, pgd.param("a", AuditTag)),
                payload=ClickPayload(target="home"),
            )
        )
    )
    ins_params = pq_jsonb_ins.bind(p=prefs, a=audit)._compile_bound(search_path=None).params
    assert {"theme": "dark", "alerts": True, "tags": ["vip"]} in ins_params
    assert {"source": "cli", "score": 3} in ins_params

    pq_jsonb_upd = pgd.prepare(
        pgd.update(MemberProfile)
        .set(prefs=pgd.param("p", ProfilePrefs))
        .where(MemberProfile.member_profile_id == pgd.param("mid", int))
    )
    assert pq_jsonb_upd.bind(p=prefs, mid=1)._compile_bound(search_path=None).params == (
        {"theme": "dark", "alerts": True, "tags": ["vip"]},
        1,
    )

    # Geometric Point/Box prepared params in case().contains / contained_by
    pq_box = pgd.prepare(
        pgd.select(Region).where(
            pgd.case(
                (Region.region_id > 0, pgd.cast(pgd.lit("((10,10),(0,0))"), Box)), else_=None
            ).contains(pgd.param("pt", Point))
        )
    )
    assert pq_box.bind(pt=Point(3, 4))._compile_bound(search_path=None).params[-1] == "(3.0,4.0)"

    pq_pt = pgd.prepare(
        pgd.select(Region).where(
            pgd.case(
                (Region.region_id > 0, pgd.cast(pgd.lit("(5,5)"), Point)), else_=None
            ).contained_by(pgd.param("bx", Box))
        )
    )
    assert (
        pq_pt.bind(bx=Box.from_bounds(0, 0, 10, 10))._compile_bound(search_path=None).params[-1]
        == "((10.0,10.0),(0.0,0.0))"
    )


def test_system_xid_cols_qualify_update_from_returning_and_write_cte() -> None:
    upd = (
        pgd.update(Region)
        .from_(Dormitory)
        .set(name="Updated")
        .where(Region.region_id == Dormitory.region_id)
        .returning(Region.region_id, pgd.xmax(Region), pgd.xmin(Region))
    )
    compiled = pgd.compile(upd)
    assert "RETURNING region.region_id, region.xmax, region.xmin" in compiled.sql

    wcte = pgd.cte(
        "upd_regions",
        pgd.update(Region)
        .set(name="Updated")
        .where(Region.region_id == 1)
        .returning(Region.region_id, pgd.xmax(Region), pgd.xmin(Region)),
    )
    assert wcte._projected_cols["xmax"] == "xid"
    assert wcte._projected_cols["xmin"] == "xid"
    outer = pgd.compile(
        pgd.with_(
            wcte,
            query=pgd.select(wcte).columns(wcte[pgd.xmax(Region)], wcte[pgd.xmin(Region)]),
        )
    )
    assert "SELECT xmax, xmin\nFROM upd_regions" in outer.sql


def test_prepared_template_reuse_zero_param_untyped_mixed_and_dml_cte_cov() -> None:
    """Verify PreparedQuery template reuse across 0-param, mixed, untyped, and custom slots."""
    from pgdorm.testing import inspect_coverage

    # 1. Zero-param PreparedQuery preserves literals on template and fast-paths .bind().
    pq_zero = pgd.prepare(pgd.select(Guest).where(Guest.guest_id == 1))
    tpl_zero = pq_zero._template(search_path=None)
    assert tpl_zero.is_template is True
    assert tpl_zero.params == (1,)
    assert tpl_zero.param_types == ("BIGINT",)
    bound_zero = pq_zero.bind()._compile_bound(search_path=None)
    assert bound_zero.is_template is False
    assert bound_zero.params == (1,)
    assert bound_zero.shape_hash == tpl_zero.shape_hash

    # 2. Mixed named param + literal keeps literal value/type on template and matches fresh compile.
    pq_mixed = pgd.prepare(
        lambda e: pgd.select(Guest).where((Guest.email == e) & (Guest.peanut_points > 5))
    )
    tpl_mixed = pq_mixed._template(search_path=None)
    assert tpl_mixed.params == (None, 5)
    assert tpl_mixed.param_types == ("TEXT", "BIGINT")
    bound_mixed = pq_mixed.bind(e="ADA@HERD.ORG")._compile_bound(search_path=None)
    fresh_mixed = pgd.compile(
        pgd.select(Guest).where((Guest.email == "ADA@HERD.ORG") & (Guest.peanut_points > 5))
    )
    assert bound_mixed.sql == fresh_mixed.sql
    assert bound_mixed.params == ("ada@herd.org", 5)
    assert bound_mixed.param_types == fresh_mixed.param_types
    assert bound_mixed.param_oids == fresh_mixed.param_oids
    assert bound_mixed.shape_hash == fresh_mixed.shape_hash

    # 3. Custom PG type param keeps custom_tags and shape_hash across template reuse.
    pq_custom = pgd.prepare(pgd.select_expr(pgd.param("tag", str, pg_type="custom:citext")))
    bound_custom = pq_custom.bind(tag="hello")._compile_bound(search_path=None)
    fresh_custom = pgd.compile(pgd.select_expr(pgd.lit("hello", pg_type="custom:citext")))
    assert bound_custom.params == ("hello",)
    assert bound_custom.custom_tags == ("custom:citext",)
    assert bound_custom.shape_hash == fresh_custom.shape_hash

    # 4. DML with explicit read CTE + RETURNING exercises _coverage_extract WriteWithQuery path.
    src_cte = pgd.cte("target_guests", pgd.select(Guest).columns(Guest.guest_id))
    dml_with_cte = pgd.with_(
        src_cte,
        query=(
            pgd.update(Guest)
            .from_(src_cte)
            .set(peanut_points=10)
            .where(Guest.guest_id == src_cte[Guest.guest_id])
            .returning(Guest.guest_id)
        ),
    )
    cov_dml_cte = inspect_coverage(dml_with_cte)
    assert cov_dml_cte.probe_sql is not None
    assert "target_guests AS (" in cov_dml_cte.probe_sql

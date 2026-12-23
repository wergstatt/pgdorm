"""Unit tests for `PreparedQuery.bind()` slot binders and `SYSTEM_XID_COLS` qualification."""

from typing import cast

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.model import Box, Point
from tests.test_support.dorm import Dormitory, Email, Guest, Region
from tests.test_support.model_fixtures import AuditTag, ClickPayload, MemberProfile, ProfilePrefs


def test_prepared_select_propagates_type_decorator_and_jsonb_binders() -> None:
    pq_typed = pg.prepare(pg.select(Guest).where(Guest.email == pg.param("e", Email)))
    bound_typed = pq_typed.bind(e="ALICE@HERD.ORG")
    assert bound_typed._cov_stmt is not None
    assert bound_typed._cov_def_callsite is not None
    assert bound_typed._compile_bound(search_path=None).params == ("alice@herd.org",)

    pq_str = pg.prepare(pg.select(Guest).where(Guest.email == pg.param("e", str)))
    assert pq_str.bind("BOB@HERD.ORG")._compile_bound(search_path=None).params == ("bob@herd.org",)

    pq_untyped = pg.prepare(pg.select(Guest).where(Guest.email == pgt.UntypedParamRef(name="e")))
    assert pq_untyped.bind(e="CAROL@HERD.ORG")._compile_bound(search_path=None).params == (
        "carol@herd.org",
    )

    pq_fn = pg.prepare(lambda e: pg.select(Guest).where(Guest.email == e))
    assert pq_fn.bind("DAVE@HERD.ORG")._compile_bound(search_path=None).params == ("dave@herd.org",)

    # in_any with untyped, list[str], list[Email], and typed param on non-decorated column
    pq_in_str = pg.prepare(pg.select(Guest).where(Guest.email.in_any(pg.param("es", list[str]))))
    assert pq_in_str.bind(es=["ALICE@HERD.ORG", "BOB@HERD.ORG"])._compile_bound(
        search_path=None
    ).params == (["alice@herd.org", "bob@herd.org"],)

    pq_in_email = pg.prepare(
        pg.select(Guest).where(Guest.email.in_any(pg.param("es", list[Email])))
    )
    assert pq_in_email.bind(["A@B.C", None])._compile_bound(search_path=None).params == (
        ["a@b.c", None],
    )

    pq_in_plain = pg.prepare(
        pg.select(Guest).where(Guest.first_name.in_any(pg.param("es", list[Email])))
    )
    assert pq_in_plain.bind(["UP@HERD.ORG"])._compile_bound(search_path=None).params == (
        ["up@herd.org"],
    )

    # between, aggregate filter + alias, coalesce, case, tuple_, and nested EXISTS subquery
    pq_between = pg.prepare(
        pg.select(Guest).where(Guest.email.between(pg.param("lo", str), pg.param("hi", str)))
    )
    assert pq_between.bind(lo="A@HERD.ORG", hi="Z@HERD.ORG")._compile_bound(
        search_path=None
    ).params == ("a@herd.org", "z@herd.org")

    pq_agg = pg.prepare(
        pg.select(Guest).columns(pg.count().filter(Guest.email == pg.param("e", str)).alias("cnt"))
    )
    assert pq_agg.bind(e="FILT@HERD.ORG")._compile_bound(search_path=None).params == (
        "filt@herd.org",
    )

    pq_sub = pg.prepare(
        pg.select(Region).where(
            pg.exists(pg.select(Guest).where(Guest.email == pg.param("e", str)))
            .alias("has_g")
            .is_true()
        )
    )
    assert pq_sub.bind(e="SUB@HERD.ORG")._compile_bound(search_path=None).params[0] == (
        "sub@herd.org"
    )

    pq_func = pg.prepare(
        pg.select(Guest).columns(
            pg.coalesce(Guest.email, pg.param("fallback", Email)).alias("eff"),
            pg.case((Guest.marketing_opt_in, Guest.email), else_=pg.param("alt", Email)).alias(
                "alt_e"
            ),
        )
    )
    assert pq_func.bind(fallback="F@HERD.ORG", alt="A@HERD.ORG")._compile_bound(
        search_path=None
    ).params == ("f@herd.org", "a@herd.org")

    # Duplicate ParamRef DAG reuse + missing binding key leaves Rust missing-param error intact
    shared_p = pg.param("e", Email)
    pq_dup = pg.prepare(
        pg.select(Guest).where((Guest.email == shared_p) | (Guest.first_name == shared_p))
    )
    assert pq_dup.bind(e="DUP@HERD.ORG")._compile_bound(search_path=None).params == (
        "dup@herd.org",
        "dup@herd.org",
    )
    with pytest.raises((ValueError, KeyError)):
        pq_dup.bind()._compile_bound(search_path=None)

    # Standalone ParamRef inside pg.cast and explicit pg_type override with TypeDecorator
    pq_cast = pg.prepare(
        pg.select(Guest).columns(
            Guest.guest_id,
            pg.cast(pg.param("e", Email), str).alias("e_txt"),
        )
    )
    assert pq_cast.bind(e="PROJ@HERD.ORG")._compile_bound(search_path=None).params == (
        "proj@herd.org",
    )

    pq_explicit_pg = pg.prepare(
        pg.select_expr(pg.func("upper", pg.param("e", Email, pg_type="text")))
    )
    assert pq_explicit_pg.bind(e="UPPER@X.COM")._compile_bound(search_path=None).params == (
        "upper@x.com",
    )

    # OrderSpec (order_by), window over(partition_by/order_by), agg_order_by, and within_group
    pq_order = pg.prepare(
        lambda e: pg.select(Guest).order_by(pg.case((Guest.email == e, 0), else_=1).asc())
    )
    assert pq_order.bind("UPPER@X.COM")._compile_bound(search_path=None).params == (
        "upper@x.com",
        0,
        1,
    )

    pq_over_single = pg.prepare(
        lambda e: pg.select(Guest).columns(
            pg.count().over(partition_by=pg.case((Guest.email == e, 1), else_=0)).alias("c")
        )
    )
    assert pq_over_single.bind("UPPER@X.COM")._compile_bound(search_path=None).params == (
        "upper@x.com",
        1,
        0,
    )

    pq_over_seq = pg.prepare(
        lambda e1, e2: pg.select(Guest).columns(
            pg.count()
            .over(
                partition_by=[Guest.guest_id, pg.case((Guest.email == e1, 1), else_=0)],
                order_by=[Guest.guest_id.asc(), pg.case((Guest.email == e2, 0), else_=1).asc()],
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

    pq_agg_order = pg.prepare(
        lambda e: pg.select(Guest).columns(
            pg.string_agg(
                Guest.first_name,
                ",",
                order_by=pg.case((Guest.email == e, 1), else_=0).asc(),
            ).alias("names")
        )
    )
    assert pq_agg_order.bind("UPPER@X.COM")._compile_bound(search_path=None).params == (
        ",",
        "upper@x.com",
        1,
        0,
    )

    pq_within = pg.prepare(
        lambda e: pg.select(Guest).columns(
            pg.func("percentile_disc", 0.5)
            .within_group(pg.case((Guest.email == e, 1), else_=0).asc())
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
    pq_upd_kw = pg.prepare(
        pg.update(Guest)
        .set(email=pg.param("e", str), first_name=pg.param("fn", str))
        .where(Guest.guest_id == pg.param("gid", int))
    )
    assert pq_upd_kw.bind(e="UPD@HERD.ORG", fn="Alice", gid=7)._compile_bound(
        search_path=None
    ).params == ("upd@herd.org", "Alice", 7)

    pq_upd_to = pg.prepare(
        pg.update(Guest)
        .set(Guest.email.to(pg.param("e", Email)))
        .where(Guest.guest_id == pg.param("gid", int))
    )
    assert pq_upd_to.bind(e="TO@HERD.ORG", gid=9)._compile_bound(search_path=None).params == (
        "to@herd.org",
        9,
    )

    # INSERT kwargs, INSERT lambda Model(...), and ON CONFLICT DO UPDATE
    pq_ins_kw = pg.prepare(
        pg.insert(Guest)
        .values(first_name=pg.param("fn", str), last_name="Herd", email=pg.param("e", str))
        .on_conflict_do_update(Guest.email, email=pg.param("e2", str))
    )
    ins_kw_params = (
        pq_ins_kw.bind(fn="Ada", e="INS@HERD.ORG", e2="UPS@HERD.ORG")
        ._compile_bound(search_path=None)
        .params
    )
    assert "Ada" in ins_kw_params
    assert "ins@herd.org" in ins_kw_params
    assert "ups@herd.org" in ins_kw_params

    pq_ins_fn = pg.prepare(
        lambda e, fn: pg.insert(Guest).values(Guest(first_name=fn, last_name="Herd", email=e))
    )
    ins_fn_params = pq_ins_fn.bind("FN@HERD.ORG", "Ada")._compile_bound(search_path=None).params
    assert "Ada" in ins_fn_params
    assert "fn@herd.org" in ins_fn_params

    # JSONB: equality, json_contains (typed vs untyped), json_get (key NOT validated as BaseModel!)
    prefs = ProfilePrefs(theme="dark", tags=["vip"])
    audit = AuditTag(source="cli", score=3)
    pq_jsonb_sel = pg.prepare(
        pg.select(MemberProfile).where(
            (MemberProfile.prefs == pg.param("p", ProfilePrefs))
            & (MemberProfile.prefs.json_text(pg.param("k", str)) == "dark")
            & MemberProfile.prefs.json_contains(pg.param("p_sub", ProfilePrefs))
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

    pq_jsonb_ins = pg.prepare(
        pg.insert(MemberProfile).values(
            MemberProfile(
                prefs=cast(ProfilePrefs, pg.param("p", ProfilePrefs)),
                audit=cast(AuditTag, pg.param("a", AuditTag)),
                payload=ClickPayload(target="home"),
            )
        )
    )
    ins_params = pq_jsonb_ins.bind(p=prefs, a=audit)._compile_bound(search_path=None).params
    assert {"theme": "dark", "alerts": True, "tags": ["vip"]} in ins_params
    assert {"source": "cli", "score": 3} in ins_params

    pq_jsonb_upd = pg.prepare(
        pg.update(MemberProfile)
        .set(prefs=pg.param("p", ProfilePrefs))
        .where(MemberProfile.member_profile_id == pg.param("mid", int))
    )
    assert pq_jsonb_upd.bind(p=prefs, mid=1)._compile_bound(search_path=None).params == (
        {"theme": "dark", "alerts": True, "tags": ["vip"]},
        1,
    )

    # Geometric Point/Box prepared params in case().contains / contained_by
    pq_box = pg.prepare(
        pg.select(Region).where(
            pg.case(
                (Region.region_id > 0, pg.cast(pg.lit("((10,10),(0,0))"), Box)), else_=None
            ).contains(pg.param("pt", Point))
        )
    )
    assert pq_box.bind(pt=Point(3, 4))._compile_bound(search_path=None).params[-1] == "(3.0,4.0)"

    pq_pt = pg.prepare(
        pg.select(Region).where(
            pg.case(
                (Region.region_id > 0, pg.cast(pg.lit("(5,5)"), Point)), else_=None
            ).contained_by(pg.param("bx", Box))
        )
    )
    assert (
        pq_pt.bind(bx=Box.from_bounds(0, 0, 10, 10))._compile_bound(search_path=None).params[-1]
        == "((10.0,10.0),(0.0,0.0))"
    )


def test_system_xid_cols_qualify_update_from_returning_and_write_cte() -> None:
    upd = (
        pg.update(Region)
        .from_(Dormitory)
        .set(name="Updated")
        .where(Region.region_id == Dormitory.region_id)
        .returning(Region.region_id, pg.xmax(Region), pg.xmin(Region))
    )
    compiled = pg.compile(upd)
    assert "RETURNING region.region_id, region.xmax, region.xmin" in compiled.sql

    wcte = pg.cte(
        "upd_regions",
        pg.update(Region)
        .set(name="Updated")
        .where(Region.region_id == 1)
        .returning(Region.region_id, pg.xmax(Region), pg.xmin(Region)),
    )
    assert wcte._projected_cols["xmax"] == "xid"
    assert wcte._projected_cols["xmin"] == "xid"
    outer = pg.compile(
        pg.with_(
            wcte,
            query=pg.select(wcte).columns(wcte[pg.xmax(Region)], wcte[pg.xmin(Region)]),
        )
    )
    assert "SELECT xmax, xmin\nFROM upd_regions" in outer.sql

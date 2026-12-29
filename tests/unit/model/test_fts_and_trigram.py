import importlib
from datetime import timedelta
from decimal import Decimal
from typing import Any
from weakref import WeakKeyDictionary

import pytest

import pgdorm as pgd
from pgdorm.enums import ExtractField
from pgdorm.model import (
    ASSOC_BINOPS,
    BINOP_PREC,
    NON_ASSOC_BINOPS,
    OP_SPECS,
    CustomType,
    ExprBase,
    Int4,
    Prec,
    RegConfig,
    resolve_pg_type,
)
from tests.test_support.dorm import DoorEvent, Dormitory, Guest, GuestReview, Room
from tests.test_support.model_fixtures import MemberProfile, ProfilePrefs


def test_mixed_numeric_and_temporal_arithmetic_sql_and_param_types() -> None:
    # Decimal / float / int arithmetic & reverse operators
    q1 = pgd.compile(
        pgd.select(DoorEvent).columns(
            DoorEvent.tariff_eur + 1,
            1 + DoorEvent.tariff_eur,
            DoorEvent.tariff_eur - 2,
            10 - DoorEvent.tariff_eur,
            DoorEvent.door_event_id * DoorEvent.tariff_eur,
            DoorEvent.tariff_eur * 3,
            3 * DoorEvent.tariff_eur,
            DoorEvent.tariff_eur / 2,
        )
    )
    assert "tariff_eur + $1" in q1.sql
    assert "$2 + tariff_eur" in q1.sql
    assert "door_event_id * tariff_eur" in q1.sql

    q2 = pgd.compile(
        pgd.select(DoorEvent).columns(
            DoorEvent.weight_kg + 1,
            2 + DoorEvent.weight_kg,
            DoorEvent.door_event_id + 1.5,
            1.5 + DoorEvent.door_event_id,
            DoorEvent.door_event_id * Decimal("2.5"),
            Decimal("2.5") / DoorEvent.door_event_id,
            DoorEvent.weight_kg + 1.5,
            DoorEvent.tariff_eur + 3_000_000_000,
        )
    )
    assert "BIGINT" in q2.param_types
    assert "DOUBLE PRECISION" in q2.param_types
    assert "NUMERIC" in q2.param_types

    # Temporal arithmetic: datetime +/- interval, datetime - datetime, date +/- int, interval * num
    delta = pgd.lit(timedelta(minutes=30))
    duration = DoorEvent.scanned_at - DoorEvent.scanned_at
    q3 = pgd.compile(
        pgd.select(DoorEvent).columns(
            DoorEvent.scanned_at + DoorEvent.door_event_id * delta,
            DoorEvent.scanned_at - delta,
            duration,
            duration * 2,
            2 * duration,
            duration * 1.5,
            duration / 2,
        )
    )
    assert "scanned_at + door_event_id * $1" in q3.sql
    assert ") * $3" in q3.sql

    q3_date = pgd.compile(
        pgd.select(Dormitory).columns(
            Dormitory.opened_on + 7,
            Dormitory.opened_on - 3,
            Dormitory.opened_on - Dormitory.opened_on,
        )
    )
    assert "opened_on + $1" in q3_date.sql

    # Untyped expr arithmetic and non-numeric fallback (bool rejected as integer parameter)
    with pytest.raises(TypeError, match="boolean"):
        _ = DoorEvent.door_event_id + True
    q_rev = pgd.compile(
        pgd.select(DoorEvent).columns(
            pgd.func("coalesce", DoorEvent.door_event_id, 0) + 1,  # ty: ignore[unsupported-operator]
            DoorEvent.badge_code + "!",  # ty: ignore[unsupported-operator]
        )
    )
    assert "coalesce(" in q_rev.sql

    # Mixed numeric comparisons
    q_cmp = pgd.compile(
        pgd.select(DoorEvent).where(
            (DoorEvent.tariff_eur > 0)
            & (DoorEvent.door_event_id < Decimal("9.5"))
            & (DoorEvent.door_event_id <= 9.5)
            & (DoorEvent.weight_kg >= 1)
            & (DoorEvent.door_event_id == Decimal(10))
            & (DoorEvent.door_event_id != 0)
            & (pgd.func("abs", DoorEvent.door_event_id) > 0)
        )
    )
    assert "tariff_eur > $1" in q_cmp.sql
    assert "door_event_id < $2" in q_cmp.sql
    assert "door_event_id <= $3" in q_cmp.sql

    # Unary negation (-col, -expr, -subquery)
    sub_pts = pgd.subquery(
        pgd.select(DoorEvent)
        .columns(DoorEvent.door_event_id)
        .order_by(DoorEvent.door_event_id.asc())
        .limit(1)
    )
    q_neg = pgd.compile(
        pgd.select(DoorEvent).columns(
            -DoorEvent.door_event_id,
            -DoorEvent.weight_kg,
            -DoorEvent.tariff_eur,
            -duration,
            -(DoorEvent.tariff_eur + 1),
            -sub_pts,
        )
    )
    assert "-door_event_id" in q_neg.sql
    assert "-weight_kg" in q_neg.sql
    assert "-tariff_eur" in q_neg.sql
    assert "-(scanned_at - scanned_at)" in q_neg.sql
    assert "-(tariff_eur + $1)" in q_neg.sql
    assert "-(\n  SELECT " in q_neg.sql


def test_full_text_search_helpers() -> None:
    search_vec = pgd.fn.to_tsvector(GuestReview.title)
    q_fts = pgd.compile(
        pgd.select(GuestReview)
        .columns(
            GuestReview.guest_review_id,
            pgd.fn.ts_rank(search_vec, pgd.fn.websearch_to_tsquery("rust pg", config="english")),
            pgd.fn.ts_rank_cd(pgd.fn.to_tsvector(GuestReview.title), pgd.fn.to_tsquery("rust")),
            pgd.fn.plainto_tsquery("hello world", config="simple"),
            pgd.fn.phraseto_tsquery("hello world"),
            pgd.fn.to_tsvector(GuestReview.title, config="english"),
        )
        .where(
            search_vec.ts_match(pgd.fn.websearch_to_tsquery("elephant"))
            & search_vec.ts_match("dorm & room")
        )
    )
    assert "ts_rank(" in q_fts.sql
    assert "ts_rank_cd(" in q_fts.sql
    assert "websearch_to_tsquery(cast($1 AS REGCONFIG), $2)" in q_fts.sql
    assert "plainto_tsquery(cast($4 AS REGCONFIG), $5)" in q_fts.sql
    assert "phraseto_tsquery($6)" in q_fts.sql
    assert "@@ websearch_to_tsquery($8)" in q_fts.sql
    assert "@@ $9" in q_fts.sql
    assert "TSQUERY" in q_fts.param_types

    # Weighted FTS: setweight() and variadic tsvector_concat()
    weighted = pgd.fn.tsvector_concat(
        pgd.fn.setweight(pgd.fn.to_tsvector(GuestReview.title, config="english"), "A"),
        pgd.fn.setweight(
            pgd.fn.to_tsvector(GuestReview.body, config="english"), pgd.enums.LexemeWeight.B
        ),
        pgd.fn.setweight(pgd.fn.to_tsvector(pgd.lit("dorm"), config="simple"), "D"),
    )
    q_w = pgd.compile(pgd.select(GuestReview).columns(weighted))
    assert 'setweight(to_tsvector(cast($1 AS REGCONFIG), title), cast($2 AS "char"))' in q_w.sql
    assert "tsvector_concat(tsvector_concat(" in q_w.sql
    for bad_weight in ("E", "a", "", 1):
        with pytest.raises(ValueError, match=r"setweight\(\) weight must be"):
            pgd.fn.setweight(search_vec, bad_weight)  # ty: ignore[invalid-argument-type]


def test_tsvector_type_annotations_compile_in_ddl() -> None:
    assert resolve_pg_type(pgd.Col[pgd.types.TsVector], col_origin=pgd.Col).pg_type == "tsvector"
    assert (
        resolve_pg_type(pgd.Col[pgd.types.TsQuery | None], col_origin=pgd.Col).pg_type == "tsquery"
    )
    with pytest.raises(TypeError, match=r"Cannot compare|Comparing Expr"):
        _ = pgd.lit(1) == None  # noqa: E711 — tests TypeError guardrail on == None


def test_ltree_expression_operators_compile_cleanly() -> None:
    path = pgd.cast(GuestReview.title, "ltree", returns=str)
    other = pgd.cast(pgd.lit("Top.Science"), "ltree", returns=str)
    q = pgd.compile(
        pgd.select(GuestReview)
        .columns(
            path.ltree_ancestor_of("Top.Science.Astronomy"),
            path.ltree_descendant_of(other),
            path.ltree_match("*.Science.*"),
            path.ltree_concat("Sub.Branch"),
            path.ltree_concat(other),
        )
        .where(path.ltree_ancestor_of("Top"))
    )
    assert "@> $1" in q.sql
    assert "<@ cast(" in q.sql
    assert "~ $3" in q.sql
    assert "|| $4" in q.sql
    assert "|| cast(" in q.sql


def test_expr_floordiv_and_interval_window_frame_bounds() -> None:
    from pgdorm import typing as pgt
    from pgdorm.enums import FrameBoundKind, FrameOffsetDir, FrameUnits

    # Floor division: int // int casts via NUMERIC + floor + BIGINT; Decimal/float use floor(a / b)
    q_div = pgd.compile(
        pgd.select(DoorEvent).columns(
            (DoorEvent.door_event_id + 1500) // 2,
            7 // DoorEvent.door_event_id,
            DoorEvent.door_event_id // pgd.param("div_i", int),
            DoorEvent.tariff_eur // 2,
            DoorEvent.tariff_eur // Decimal("2.5"),
            Decimal(10) // DoorEvent.door_event_id,
            DoorEvent.door_event_id // Decimal(2),
            DoorEvent.weight_kg // 2,
            DoorEvent.weight_kg // 2.5,
            10.0 // DoorEvent.door_event_id,
            DoorEvent.door_event_id // 2.0,
        )
    )
    assert "cast(floor(cast(door_event_id + $1 AS NUMERIC) / $2) AS BIGINT)" in q_div.sql
    assert "cast(floor(cast($3 AS NUMERIC) / door_event_id) AS BIGINT)" in q_div.sql
    assert "floor(tariff_eur / $5)" in q_div.sql
    assert "floor(tariff_eur / $6)" in q_div.sql
    assert "floor($7 / door_event_id)" in q_div.sql
    assert "floor(door_event_id / $8)" in q_div.sql
    assert "floor(weight_kg / $9)" in q_div.sql
    assert "floor(weight_kg / $10)" in q_div.sql
    assert "floor($11 / door_event_id)" in q_div.sql
    assert "floor(door_event_id / $12)" in q_div.sql

    # Subquery carrier recompilation through __floordiv__ and __rfloordiv__
    sub_int = pgd.subquery(
        pgd.select(DoorEvent)
        .columns(DoorEvent.door_event_id)
        .order_by(DoorEvent.door_event_id.asc())
        .limit(1)
    )
    q_sub_div = pgd.compile(
        pgd.select(DoorEvent).columns(sub_int // 2, 10 // sub_int),
        search_path="tenant_a",
    )
    assert "cast(floor(cast((\n  SELECT" in q_sub_div.sql
    assert "AS BIGINT)" in q_sub_div.sql

    # RANGE BETWEEN timedelta / Decimal / float window frame bounds
    q_frames = pgd.compile(
        pgd.select(DoorEvent).columns(
            pgd.fn.sum(DoorEvent.door_event_id).over(
                order_by=DoorEvent.scanned_at.asc(),
                frame=pgd.fn.range_between(
                    (timedelta(minutes=5), FrameOffsetDir.PRECEDING),
                    FrameBoundKind.CURRENT_ROW,
                ),
            ),
            pgd.fn.sum(DoorEvent.tariff_eur).over(
                order_by=DoorEvent.tariff_eur.asc(),
                frame=pgd.fn.range_between(
                    (Decimal(0), FrameOffsetDir.PRECEDING),
                    (Decimal("12.50"), FrameOffsetDir.FOLLOWING),
                ),
            ),
            pgd.fn.sum(DoorEvent.weight_kg).over(
                order_by=DoorEvent.weight_kg.asc(),
                frame=pgd.fn.range_between(
                    (0.0, FrameOffsetDir.PRECEDING),
                    (5.5, FrameOffsetDir.FOLLOWING),
                ),
            ),
        )
    )
    assert "RANGE BETWEEN $1 PRECEDING AND CURRENT ROW" in q_frames.sql
    assert "RANGE BETWEEN $2 PRECEDING AND $3 FOLLOWING" in q_frames.sql
    assert "RANGE BETWEEN $4 PRECEDING AND $5 FOLLOWING" in q_frames.sql

    # Validation edge cases: bad tuple arity, bool, negatives, NaN, Inf, non-RANGE units
    bad_tuple: Any = (1,)
    with pytest.raises(pgd.errors.QueryBuildError, match="2-tuple"):
        pgt.WindowFrame(units=FrameUnits.RANGE, start=bad_tuple)

    for bad_val in (
        True,
        "5 minutes",
        -1,
        timedelta(seconds=-1),
        Decimal("-0.01"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        -0.5,
        float("nan"),
        float("inf"),
        float("-inf"),
    ):
        bad_bound: Any = (bad_val, FrameOffsetDir.PRECEDING)
        with pytest.raises(pgd.errors.QueryBuildError):
            pgt.WindowFrame(units=FrameUnits.RANGE, start=bad_bound)

    for non_range_unit in (FrameUnits.ROWS, FrameUnits.GROUPS):
        for non_int_off in (timedelta(minutes=5), Decimal("1.5"), 2.5):
            with pytest.raises(pgd.errors.QueryBuildError, match=r"requires FrameUnits\.RANGE"):
                pgt.WindowFrame(
                    units=non_range_unit,
                    start=(non_int_off, FrameOffsetDir.PRECEDING),
                )


def test_subquery_carrier_propagates_across_expr_and_builder_methods() -> None:
    sub_str = pgd.subquery(
        pgd.select(Dormitory)
        .columns(Dormitory.name)
        .order_by(Dormitory.dormitory_id.asc())
        .limit(1)
    )
    sub_int = pgd.subquery(
        pgd.select(DoorEvent)
        .columns(DoorEvent.door_event_id)
        .order_by(DoorEvent.door_event_id.asc())
        .limit(1)
    )
    sub_ts = pgd.subquery(
        pgd.select(DoorEvent)
        .columns(DoorEvent.scanned_at)
        .order_by(DoorEvent.door_event_id.asc())
        .limit(1)
    )
    sub_ltree = pgd.subquery(
        pgd.select(Dormitory)
        .columns(Dormitory.name.cast("ltree", returns=str))
        .order_by(Dormitory.dormitory_id.asc())
        .limit(1)
    )
    sub_tsv = pgd.subquery(
        pgd.select(Dormitory)
        .columns(pgd.fn.to_tsvector(Dormitory.name))
        .order_by(Dormitory.dormitory_id.asc())
        .limit(1)
    )

    wrapped: tuple[ExprBase, ...] = (
        sub_int % 3,
        sub_str.concat("-x"),
        sub_str.like("a%"),
        sub_str.not_like("b%"),
        sub_str.ilike("c%"),
        sub_ltree.ltree_ancestor_of("a.b"),
        sub_ltree.ltree_descendant_of("a.b"),
        sub_ltree.ltree_match("*.b"),
        sub_ltree.ltree_concat("b"),
        sub_tsv.ts_match("elephant"),
        sub_str.collate("C"),
        sub_ts.at_time_zone("UTC"),
        pgd.fn.to_tsvector(sub_str),
        pgd.fn.to_tsvector(sub_str, config="english"),
        pgd.fn.ts_rank(pgd.fn.to_tsvector(sub_str), "elephant"),
        pgd.fn.ts_rank_cd(pgd.fn.to_tsvector(sub_str), "elephant"),
        pgd.fn.setweight(pgd.fn.to_tsvector(sub_str), "A"),
        pgd.fn.tsvector_concat(pgd.fn.to_tsvector(sub_str), pgd.fn.to_tsvector(sub_str)),
        pgd.fn.extract(ExtractField.EPOCH, sub_ts),
        pgd.tuple_(sub_int, DoorEvent.door_event_id),
    )
    for expr in wrapped:
        assert getattr(expr, "_subqueries", ()), f"dropped _subqueries: {expr!r}"
        assert pgd.compile(pgd.select(DoorEvent).columns(expr), search_path="tenant_s").sql
    assert (
        getattr(pgd.tuple_(DoorEvent.door_event_id, DoorEvent.scanned_at), "_subqueries", ()) == ()
    )

    # DTO field caches use WeakKeyDictionary so dynamic Table subclasses can be GC'd cleanly.
    dto_cache_mod = importlib.import_module("pgdorm.model._schema._dto_cache")
    assert isinstance(dto_cache_mod._CREATE_FIELDS_CACHE, WeakKeyDictionary)
    assert isinstance(dto_cache_mod._PATCH_META_CACHE, WeakKeyDictionary)
    assert dto_cache_mod.create_fields_for(Dormitory) == dto_cache_mod.create_fields_for(Dormitory)
    assert dto_cache_mod.patch_meta_for(Dormitory) == dto_cache_mod.patch_meta_for(Dormitory)


def test_json_sql_side_doors_blocked_and_typed_literals() -> None:
    hint = (
        r"Query a real column instead\. Promote the field out of the model, "
        r"or load the document and filter in Python\."
    )

    # 1. Built-in PostgreSQL JSON functions (bare, pg_catalog., uppercase, SQL/JSON keywords) fail
    assert "jsonb_path_exists" in pgd.model.forbidden_json_builtins()
    for fn_name in (
        "jsonb_path_exists",
        "pg_catalog.jsonb_path_exists",
        "JSONB_EXTRACT_PATH_TEXT",
        "json_build_object",
        "jsonb_agg",
        "row_to_json",
        "to_jsonb",
        "json_value",
        "pg_catalog.json_exists",
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match=hint):
            pgd.func(fn_name, MemberProfile.prefs)

    # User-defined functions with "json" in the name or in a user schema remain allowed,
    # as do the 9 multi-type PG built-ins (numeric, int4, to_tsvector, ts_headline, ...).
    assert "import_json_feed(" in pgd.compile(pgd.select_expr(pgd.func("import_json_feed"))).sql
    assert (
        "app.jsonb_path_exists("
        in pgd.compile(pgd.select_expr(pgd.func("app.jsonb_path_exists", "x"))).sql
    )
    assert "to_tsvector(" in pgd.compile(pgd.select_expr(pgd.func("to_tsvector", "abc"))).sql
    assert "numeric(" in pgd.compile(pgd.select_expr(pgd.func("numeric", 1))).sql

    # 2. contains() / contained_by() / concat() / arithmetic reject jsonb columns
    bad_prefs: Any = MemberProfile.prefs
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        bad_prefs.contains(ProfilePrefs(theme="dark"))
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        bad_prefs.contains("dark")
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        bad_prefs.contained_by(ProfilePrefs(theme="dark"))
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        pgd.lit("x").contains(bad_prefs)
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        Room.amenities.contained_by(bad_prefs)
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        bad_prefs.concat("x")
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        Guest.first_name.concat(bad_prefs)
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        _ = MemberProfile.prefs - "theme"  # ty: ignore[unsupported-operator]

    # 3. InfixOp rejects JSON operator symbols; .op() rejects any operator on jsonb columns
    for sym in ("->", "->>", "#>", "#>>", "#-", "?", "?|", "?&", "@?"):
        with pytest.raises(pgd.errors.SchemaLintError, match=hint):
            pgd.InfixOp(sym, returns=str)

    # Direct bypass of InfixOp.__init__ is still caught by Expr.op()
    forged = object.__new__(pgd.InfixOp)
    forged.symbol = "->>"
    forged.returns = str
    forged.extension = None
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        GuestReview.title.op(forged, "theme")

    at_gt = pgd.InfixOp("@>", returns=bool)
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        MemberProfile.prefs.op(at_gt, MemberProfile.opt_prefs)
    with pytest.raises(pgd.errors.QueryBuildError, match=hint):
        GuestReview.title.op(at_gt, MemberProfile.prefs)

    # 4. Whole-document operations remain allowed on jsonb columns; pgd.jsonb rejects index=
    q_whole = pgd.compile(
        pgd.select(MemberProfile).where(
            (MemberProfile.prefs == ProfilePrefs(theme="dark"))
            & (MemberProfile.prefs != ProfilePrefs(theme="light"))
            & MemberProfile.opt_prefs.is_null()
            & MemberProfile.prefs.is_not_null()
            & MemberProfile.prefs.is_distinct_from(MemberProfile.opt_prefs)
        )
    )
    assert "prefs = $1" in q_whole.sql
    assert "prefs <> $2" in q_whole.sql
    assert "opt_prefs IS NULL" in q_whole.sql
    assert "prefs IS NOT NULL" in q_whole.sql
    assert "prefs IS DISTINCT FROM opt_prefs" in q_whole.sql

    bad_jsonb: Any = pgd.jsonb
    with pytest.raises(TypeError, match="index"):
        bad_jsonb(index=True)

    # 5. Typed literals & CustomType casts
    assert resolve_pg_type(pgd.Col[RegConfig], col_origin=pgd.Col).pg_type == "regconfig"
    q_lits = pgd.compile(
        pgd.select(GuestReview).columns(
            pgd.lit(7, pg_type=Int4),
            pgd.lit(["x", "y"], pg_type=list[str]),
            pgd.lit(12, pg_type=Int4),
            pgd.lit("english", pg_type=RegConfig),
            pgd.lit("[1,2]", pg_type=CustomType("vector(2)")),
            pgd.cast("english", RegConfig),
            pgd.cast("[1,2]", CustomType("vector(2)"), returns=str),
            GuestReview.title.cast(CustomType("citext"), returns=str),
        )
    )
    assert q_lits.param_types[:5] == ("INTEGER", "TEXT[]", "INTEGER", "REGCONFIG", "vector(2)")
    assert "AS REGCONFIG" in q_lits.sql
    assert "AS vector(2)" in q_lits.sql
    assert "AS citext" in q_lits.sql

    with pytest.raises(pgd.errors.QueryBuildError, match="requires returns="):
        pgd.cast("[1,2]", CustomType("vector(2)"))  # ty: ignore[invalid-type-form]
    with pytest.raises(pgd.errors.QueryBuildError, match="requires returns="):
        GuestReview.title.cast(CustomType("citext"))  # ty: ignore[invalid-type-form]


def test_domain_operator_receiver_runtime_checks_and_op_specs_single_source() -> None:
    """Wrong receivers with a known pg_type raise QueryBuildError; OP_SPECS is single-source."""
    # Single-source renderer & operator table shared identically by DDL, policy, and DML.
    render_mod = importlib.import_module("pgdorm.model._expr._render")
    writer_mod = importlib.import_module("pgdorm.query._compile._writer")
    assert render_mod.Prec is Prec
    assert render_mod.BINOP_PREC is BINOP_PREC
    assert render_mod.NON_ASSOC_BINOPS is NON_ASSOC_BINOPS
    assert {"+", "*", "||"} <= ASSOC_BINOPS
    assert issubclass(writer_mod.SqlWriter, render_mod.ExprRenderCtx)
    assert not hasattr(writer_mod, "_NODE_DISPATCH")
    assert {"=", "<>", "!=", "<", "<=", ">", ">="} <= NON_ASSOC_BINOPS
    assert OP_SPECS["ts_match"].sql == "@@"
    assert OP_SPECS["ltree_match"].receivers == frozenset({"ltree", "custom:ltree"})

    # Plain text columns are statically `str` but rejected at runtime for ltree/tsvector/inet/etc.
    text_col: Any = Guest.first_name
    for fn, name in (
        (lambda: text_col.ts_match("elephant"), "ts_match"),
        (lambda: text_col.ltree_ancestor_of("a.b"), "ltree_ancestor_of"),
        (lambda: text_col.ltree_descendant_of("a.b"), "ltree_descendant_of"),
        (lambda: text_col.ltree_match("a.*"), "ltree_match"),
        (lambda: text_col.ltree_concat("b"), "ltree_concat"),
        (lambda: text_col.inet_contained_by("10.0.0.0/8"), "inet_contained_by"),
        (lambda: text_col.inet_contained_by_or_eq("10.0.0.0/8"), "inet_contained_by_or_eq"),
        (lambda: text_col.inet_contains("10.0.0.1"), "inet_contains"),
        (lambda: text_col.inet_contains_or_eq("10.0.0.1"), "inet_contains_or_eq"),
        (lambda: text_col.at_time_zone("UTC"), "at_time_zone"),
        (lambda: text_col.contained_by(["a"]), "contained_by"),
        (lambda: text_col.overlaps(["a"]), "overlaps"),
        (text_col.is_true, "is_true"),
        (text_col.is_not_true, "is_not_true"),
        (text_col.is_false, "is_false"),
        (text_col.is_not_false, "is_not_false"),
    ):
        with pytest.raises(
            pgd.errors.QueryBuildError,
            match=rf"{name}\(\) is not valid on column 'first_name' of PostgreSQL type 'text'",
        ):
            fn()

    # Numeric columns are rejected for string, containment, temporal, and domain operators.
    int_col: Any = Guest.guest_id
    for fn, name in (
        (lambda: int_col.like("a%"), "like"),
        (lambda: int_col.not_like("a%"), "not_like"),
        (lambda: int_col.ilike("a%"), "ilike"),
        (lambda: int_col.not_ilike("a%"), "not_ilike"),
        (lambda: int_col.startswith("a"), "startswith"),
        (lambda: int_col.endswith("z"), "endswith"),
        (lambda: int_col.like_template(t"1%"), "like_template"),
        (lambda: int_col.ilike_template(t"1%"), "ilike_template"),
        (lambda: int_col.regex("^a"), "regex"),
        (lambda: int_col.not_regex("^a"), "not_regex"),
        (lambda: int_col.iregex("^a"), "iregex"),
        (lambda: int_col.not_iregex("^a"), "not_iregex"),
        (lambda: int_col.concat("x"), "concat"),
        (lambda: int_col.collate("C"), "collate"),
        (lambda: int_col.contains("x"), "contains"),
        (lambda: int_col.overlaps([1]), "overlaps"),
    ):
        with pytest.raises(
            pgd.errors.QueryBuildError,
            match=rf"{name}\(\) is not valid on column 'guest_id' of PostgreSQL type 'int8'",
        ):
            fn()

    # Non-column expression reports 'expression' instead of a column name.
    bad_lit: Any = pgd.lit(1)
    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=r"ts_match\(\) is not valid on expression of PostgreSQL type 'int8'",
    ):
        bad_lit.ts_match("elephant")

    # Bounded varchar(n), multirange, and untyped (_pg_type=None) expressions pass receiver checks.
    varchar_expr = Guest.first_name.cast(CustomType("varchar(50)"), returns=str)
    assert "LIKE" in varchar_expr.like("A%").to_ddl_sql()
    mr_expr: Any = pgd.lit([pgd.types.Range(1, 3)], pg_type="int4multirange")
    assert "&&" in mr_expr.overlaps(mr_expr).to_ddl_sql()
    untyped: Any = pgd.func("custom_expr", Guest.first_name)
    assert "@@" in untyped.ts_match("elephant").to_ddl_sql()

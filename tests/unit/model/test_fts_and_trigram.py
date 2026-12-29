import importlib
from datetime import timedelta
from decimal import Decimal
from typing import Any
from weakref import WeakKeyDictionary

import pytest

import pgdorm as pgd
from pgdorm.enums import ExtractField, IndexMethod
from pgdorm.model import CustomType, ExprBase, Int4, RegConfig, resolve_pg_type
from tests.test_support.dorm import DoorEvent, Dormitory, GuestReview
from tests.test_support.model_fixtures import AuditTag, MemberProfile, ProfilePrefs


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


def test_json_object_helper() -> None:
    empty_q = pgd.compile(pgd.select_expr(pgd.fn.json_object()))
    assert empty_q.sql == "SELECT json_build_object()"

    small_q = pgd.compile(
        pgd.select(GuestReview).columns(
            pgd.fn.json_object(id=GuestReview.guest_review_id, title=GuestReview.title)
        )
    )
    assert "json_build_object($1, guest_review_id, $2, title)" in small_q.sql

    # >50 fields automatically chunk into (jsonb_build_object(...) || ...)::json
    many_fields = {f"f{i}": i for i in range(55)}
    chunked_q = pgd.compile(pgd.select_expr(pgd.fn.json_object(**many_fields)))
    assert "cast(jsonb_build_object(" in chunked_q.sql
    assert " || jsonb_build_object(" in chunked_q.sql
    assert " AS JSON)" in chunked_q.sql


def test_full_text_search_and_whole_row_helpers() -> None:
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

    # Whole-row references on Table and aliased Table + expression argument
    rev = GuestReview.alias("r")
    q_row = pgd.compile(
        pgd.select(rev).columns(
            pgd.table_row(rev),
            pgd.fn.row_to_json(rev),
            pgd.fn.to_jsonb(rev),
            pgd.fn.row_to_json(pgd.table_row(GuestReview)),
            pgd.fn.to_jsonb(rev.title),
        )
    )
    assert "r" in q_row.sql
    assert "row_to_json(r)" in q_row.sql
    assert "to_jsonb(r)" in q_row.sql
    assert "row_to_json(guest_review)" in q_row.sql
    assert "to_jsonb(r.title)" in q_row.sql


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

    big_fields = {f"k{i}": sub_str if i == 0 else i for i in range(52)}
    wrapped: tuple[ExprBase, ...] = (
        sub_int % 3,
        sub_str.concat("-x"),
        sub_str.like("a%"),
        sub_str.not_like("b%"),
        sub_str.ilike("c%"),
        sub_str.ltree_ancestor_of("a.b"),
        sub_str.ltree_descendant_of("a.b"),
        sub_str.ltree_match("*.b"),
        sub_str.ltree_concat("b"),
        sub_str.ts_match("elephant"),
        sub_str.collate("C"),
        sub_ts.at_time_zone("UTC"),
        pgd.fn.json_object(a=sub_str, b=1),
        pgd.fn.json_object(**big_fields),
        pgd.fn.to_tsvector(sub_str),
        pgd.fn.to_tsvector(sub_str, config="english"),
        pgd.fn.ts_rank(pgd.fn.to_tsvector(sub_str), "elephant"),
        pgd.fn.ts_rank_cd(pgd.fn.to_tsvector(sub_str), "elephant"),
        pgd.fn.setweight(pgd.fn.to_tsvector(sub_str), "A"),
        pgd.fn.tsvector_concat(pgd.fn.to_tsvector(sub_str), pgd.fn.to_tsvector(sub_str)),
        pgd.fn.row_to_json(sub_str),
        pgd.fn.to_jsonb(sub_str),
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
    dto_mod = importlib.import_module("pgdorm.model._schema._dto")
    assert isinstance(dto_mod._CREATE_FIELDS_CACHE, WeakKeyDictionary)
    assert isinstance(dto_mod._PATCH_META_CACHE, WeakKeyDictionary)
    assert dto_mod._create_fields_for(Dormitory) == dto_mod._create_fields_for(Dormitory)
    assert dto_mod._patch_meta_for(Dormitory) == dto_mod._patch_meta_for(Dormitory)


def test_jsonb_query_operators_and_typed_literals() -> None:
    from pgdorm import typing as pgt

    p_key = pgd.param("k", str)
    p_obj = pgt.UntypedParamRef(name="obj")
    p_keys = pgd.param("keys", list[str])

    q = pgd.compile(
        pgd.select(MemberProfile)
        .columns(
            MemberProfile.prefs.json_get("theme"),
            MemberProfile.prefs.json_get(0),
            MemberProfile.prefs.json_get(p_key),
            MemberProfile.prefs.json_get(GuestReview.title),
            MemberProfile.prefs.json_text("theme"),
            MemberProfile.prefs.json_text(1),
            MemberProfile.prefs.json_contains(ProfilePrefs(theme="dark")),
            MemberProfile.prefs.json_contains(AuditTag(source="web")),
            MemberProfile.prefs.json_contains({"theme": "dark"}),
            MemberProfile.prefs.json_contains(p_obj),
            MemberProfile.prefs.json_contains(MemberProfile.opt_prefs),
            MemberProfile.prefs.json_has_key("theme"),
            MemberProfile.prefs.json_has_key(p_key),
            MemberProfile.prefs.json_has_key(GuestReview.title),
            MemberProfile.prefs.json_has_any_key(["theme", "alerts"]),
            MemberProfile.prefs.json_has_any_key(p_keys),
            MemberProfile.prefs.json_has_any_key(pgd.lit(["a", "b"], pg_type=list[str])),
            MemberProfile.prefs.json_has_all_keys(("theme", "tags")),
        )
        .where(MemberProfile.prefs.json_text("theme") == "dark")
    )
    assert "->" in q.sql
    assert "->>" in q.sql
    assert "@>" in q.sql
    assert "?" in q.sql
    assert "?|" in q.sql
    assert "?&" in q.sql

    bad: Any = True
    with pytest.raises(TypeError, match="JSONB key must be str or int"):
        MemberProfile.prefs.json_get(bad)
    with pytest.raises(TypeError, match=r"json_has_key.*expects a str key"):
        MemberProfile.prefs.json_has_key(bad)
    with pytest.raises(TypeError, match="expects a sequence of str keys"):
        MemberProfile.prefs.json_has_any_key("theme")
    with pytest.raises(TypeError, match="keys must all be str"):
        MemberProfile.prefs.json_has_all_keys(["ok", bad])

    assert resolve_pg_type(pgd.Col[RegConfig], col_origin=pgd.Col).pg_type == "regconfig"
    q_lits = pgd.compile(
        pgd.select_expr(
            pgd.lit(7, pg_type=Int4),
            pgd.lit(["x", "y"], pg_type=list[str]),
            pgd.lit(12, pg_type=Int4),
            pgd.lit("english", pg_type=RegConfig),
            pgd.lit("[1,2]", pg_type=CustomType("vector(2)")),
            pgd.cast("english", RegConfig),
            pgd.cast("[1,2]", CustomType("vector(2)"), returns=str),
            MemberProfile.prefs.json_text("theme").cast(CustomType("citext"), returns=str),
        )
    )
    assert q_lits.param_types[:5] == ("INTEGER", "TEXT[]", "INTEGER", "REGCONFIG", "vector(2)")
    assert "AS REGCONFIG" in q_lits.sql
    assert "AS vector(2)" in q_lits.sql
    assert "AS citext" in q_lits.sql

    with pytest.raises(pgd.errors.QueryBuildError, match="requires returns="):
        pgd.cast("[1,2]", CustomType("vector(2)"))  # ty: ignore[invalid-type-form]
    with pytest.raises(pgd.errors.QueryBuildError, match="requires returns="):
        MemberProfile.prefs.json_text("theme").cast(CustomType("citext"))  # ty: ignore[invalid-type-form]

    with pytest.raises(ValueError, match="Multiple indexes match"):
        pgd.index_name(MemberProfile, MemberProfile.prefs)
    with pytest.raises(ValueError, match="Multiple indexes match"):
        pgd.index_name(MemberProfile, MemberProfile.prefs, using=IndexMethod.GIN)

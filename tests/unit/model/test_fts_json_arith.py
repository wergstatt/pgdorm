from datetime import timedelta
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.model import resolve_pg_type
from tests.test_support.dorm import DoorEvent, Dormitory, GuestReview


def test_mixed_numeric_and_temporal_arithmetic_sql_and_param_types() -> None:
    # Decimal / float / int arithmetic & reverse operators
    q1 = pg.compile(
        pg.select(DoorEvent).columns(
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

    q2 = pg.compile(
        pg.select(DoorEvent).columns(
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
    delta = pg.lit(timedelta(minutes=30))
    duration = DoorEvent.scanned_at - DoorEvent.scanned_at
    q3 = pg.compile(
        pg.select(DoorEvent).columns(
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

    q3_date = pg.compile(
        pg.select(Dormitory).columns(
            Dormitory.opened_on + 7,
            Dormitory.opened_on - 3,
            Dormitory.opened_on - Dormitory.opened_on,
        )
    )
    assert "opened_on + $1" in q3_date.sql

    # Untyped expr arithmetic and non-numeric fallback (bool rejected as integer parameter)
    with pytest.raises(TypeError, match="boolean"):
        _ = DoorEvent.door_event_id + True
    q_rev = pg.compile(
        pg.select(DoorEvent).columns(
            pg.func("coalesce", DoorEvent.door_event_id, 0) + 1,
            DoorEvent.badge_code + "!",
        )
    )
    assert "coalesce(" in q_rev.sql

    # Mixed numeric comparisons
    q_cmp = pg.compile(
        pg.select(DoorEvent).where(
            (DoorEvent.tariff_eur > 0)
            & (DoorEvent.door_event_id < Decimal("9.5"))
            & (DoorEvent.door_event_id <= 9.5)
            & (DoorEvent.weight_kg >= 1)
            & (DoorEvent.door_event_id == Decimal(10))
            & (DoorEvent.door_event_id != 0)
            & (pg.func("abs", DoorEvent.door_event_id) > 0)
        )
    )
    assert "tariff_eur > $1" in q_cmp.sql
    assert "door_event_id < $2" in q_cmp.sql
    assert "door_event_id <= $3" in q_cmp.sql


def test_json_object_helper() -> None:
    empty_q = pg.compile(pg.select_expr(pg.json_object()))
    assert empty_q.sql == "SELECT json_build_object()"

    small_q = pg.compile(
        pg.select(GuestReview).columns(
            pg.json_object(id=GuestReview.guest_review_id, title=GuestReview.title)
        )
    )
    assert "json_build_object($1, guest_review_id, $2, title)" in small_q.sql

    # >50 fields automatically chunk into (jsonb_build_object(...) || ...)::json
    many_fields = {f"f{i}": i for i in range(55)}
    chunked_q = pg.compile(pg.select_expr(pg.json_object(**many_fields)))
    assert "cast(jsonb_build_object(" in chunked_q.sql
    assert " || jsonb_build_object(" in chunked_q.sql
    assert " AS JSON)" in chunked_q.sql


def test_full_text_search_and_whole_row_helpers() -> None:
    search_vec = pg.to_tsvector(GuestReview.title)
    q_fts = pg.compile(
        pg.select(GuestReview)
        .columns(
            GuestReview.guest_review_id,
            pg.ts_rank(search_vec, pg.websearch_to_tsquery("rust pg", config="english")),
            pg.ts_rank_cd(pg.to_tsvector(GuestReview.title), pg.to_tsquery("rust")),
            pg.plainto_tsquery("hello world", config="simple"),
            pg.phraseto_tsquery("hello world"),
            pg.to_tsvector(GuestReview.title, config="english"),
        )
        .where(
            search_vec.ts_match(pg.websearch_to_tsquery("elephant"))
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

    # Whole-row references on Table and aliased Table + expression argument
    rev = GuestReview.alias("r")
    q_row = pg.compile(
        pg.select(rev).columns(
            pg.table_row(rev),
            pg.row_to_json(rev),
            pg.to_jsonb(rev),
            pg.row_to_json(pg.table_row(GuestReview)),
            pg.to_jsonb(rev.title),
        )
    )
    assert "r" in q_row.sql
    assert "row_to_json(r)" in q_row.sql
    assert "to_jsonb(r)" in q_row.sql
    assert "row_to_json(guest_review)" in q_row.sql
    assert "to_jsonb(r.title)" in q_row.sql


def test_tsvector_type_annotations_compile_in_ddl() -> None:
    assert resolve_pg_type(pg.Col[pg.TsVector], col_origin=pg.Col).pg_type == "tsvector"
    assert resolve_pg_type(pg.Col[pg.TsQuery | None], col_origin=pg.Col).pg_type == "tsquery"
    with pytest.raises(TypeError, match=r"Cannot compare|Comparing Expr"):
        _ = pg.lit(1) == None  # noqa: E711 — tests TypeError guardrail on == None


def test_ltree_expression_operators_compile_cleanly() -> None:
    path = pg.cast(GuestReview.title, "ltree")
    other = pg.cast(pg.lit("Top.Science"), "ltree")
    q = pg.compile(
        pg.select(GuestReview)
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

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pg


class Article(pg.Table, schema="public"):
    article_id: pg.Col[int] = pg.pk(default=pg.identity())
    title: pg.Col[str] = pg.col()
    price: pg.Col[Decimal] = pg.col()
    rating: pg.Col[float] = pg.col()
    views: pg.Col[int] = pg.col()
    published_on: pg.Col[date] = pg.col()
    created_at: pg.Col[datetime] = pg.col()
    duration: pg.Col[timedelta] = pg.col()
    meta: pg.Col[pg.Jsonb[pg.JsonObject]] = pg.col()
    search_vec: pg.Col[pg.TsVector] = pg.col()
    saved_query: pg.Col[pg.TsQuery | None] = pg.col(default=None)
    saved_path: pg.Col[pg.JsonPath | None] = pg.col(default=None)


def test_mixed_numeric_and_temporal_arithmetic_sql_and_param_types() -> None:
    # Decimal / float / int arithmetic & reverse operators
    q1 = pg.compile(
        pg.select(Article).columns(
            Article.price + 1,
            1 + Article.price,
            Article.price - 2,
            10 - Article.price,
            Article.views * Article.price,
            Article.price * 3,
            3 * Article.price,
            Article.price / 2,
        )
    )
    assert "price + $1" in q1.sql
    assert "$2 + price" in q1.sql
    assert "views * price" in q1.sql

    q2 = pg.compile(
        pg.select(Article).columns(
            Article.rating + 1,
            2 + Article.rating,
            Article.views + 1.5,
            1.5 + Article.views,
            Article.views * Decimal("2.5"),
            Decimal("2.5") / Article.views,
            Article.rating + 1.5,
            Article.price + 3_000_000_000,
        )
    )
    assert "BIGINT" in q2.param_types
    assert "DOUBLE PRECISION" in q2.param_types
    assert "NUMERIC" in q2.param_types

    # Temporal arithmetic: datetime +/- interval, datetime - datetime, date +/- int, interval * num
    delta = pg.lit(timedelta(minutes=30))
    q3 = pg.compile(
        pg.select(Article).columns(
            Article.created_at + Article.views * delta,
            Article.created_at - delta,
            Article.created_at - Article.created_at,
            Article.published_on + 7,
            Article.published_on - 3,
            Article.published_on - Article.published_on,
            Article.duration * 2,
            2 * Article.duration,
            Article.duration * 1.5,
            Article.duration / 2,
        )
    )
    assert "created_at + views * $1" in q3.sql
    assert "published_on + $3" in q3.sql
    assert "duration * $5" in q3.sql

    # Untyped expr arithmetic and non-numeric fallback (bool rejected as integer parameter)
    with pytest.raises(TypeError, match="boolean"):
        _ = Article.views + True
    q_rev = pg.compile(
        pg.select(Article).columns(
            pg.func("coalesce", Article.views, 0) + 1,
            Article.title + "!",
        )
    )
    assert "coalesce(" in q_rev.sql

    # Mixed numeric comparisons
    q_cmp = pg.compile(
        pg.select(Article).where(
            (Article.price > 0)
            & (Article.views < Decimal("9.5"))
            & (Article.views <= 9.5)
            & (Article.rating >= 1)
            & (Article.views == Decimal(10))
            & (Article.views != 0)
            & (pg.func("abs", Article.views) > 0)
        )
    )
    assert "price > $1" in q_cmp.sql
    assert "views < $2" in q_cmp.sql
    assert "views <= $3" in q_cmp.sql


def test_json_object_and_sql_json_path_helpers() -> None:
    empty_q = pg.compile(pg.select_expr(pg.json_object()))
    assert empty_q.sql == "SELECT json_build_object()"

    small_q = pg.compile(
        pg.select(Article).columns(pg.json_object(id=Article.article_id, title=Article.title))
    )
    assert "json_build_object($1, article_id, $2, title)" in small_q.sql

    # >50 fields automatically chunk into (jsonb_build_object(...) || ...)::json
    many_fields = {f"f{i}": i for i in range(55)}
    chunked_q = pg.compile(pg.select_expr(pg.json_object(**many_fields)))
    assert "cast(jsonb_build_object(" in chunked_q.sql
    assert " || jsonb_build_object(" in chunked_q.sql
    assert " AS JSON)" in chunked_q.sql

    # jsonpath cast + jsonb_path_* helpers
    cast_path = pg.cast(pg.lit("$.items[*]"), "jsonpath")
    q_path = pg.compile(
        pg.select(Article)
        .columns(
            pg.jsonb_path_query_array(Article.meta, "$.tags[*]"),
            pg.jsonb_path_query_first(Article.meta, cast_path, vars={"min": 1}, silent=True),
            pg.jsonb_path_query_first(Article.meta, "$.x", silent=False),
            pg.jsonb_path_query_array(Article.meta, "$.y", vars=pg.lit({"k": 2})),
        )
        .where(
            pg.jsonb_path_exists(Article.meta, "$.active")
            & pg.jsonb_path_match(Article.meta, "$.score > $min", vars={"min": 5})
        )
    )
    assert "jsonb_path_query_array(" in q_path.sql
    assert "jsonb_path_query_first(" in q_path.sql
    assert "jsonb_path_exists(" in q_path.sql
    assert "jsonb_path_match(" in q_path.sql
    assert "cast($2 AS JSONPATH)" in q_path.sql
    assert "JSONPATH" in q_path.param_types


def test_full_text_search_and_whole_row_helpers() -> None:
    q_fts = pg.compile(
        pg.select(Article)
        .columns(
            Article.article_id,
            pg.ts_rank(Article.search_vec, pg.websearch_to_tsquery("rust pg", config="english")),
            pg.ts_rank_cd(pg.to_tsvector(Article.title), pg.to_tsquery("rust")),
            pg.plainto_tsquery("hello world", config="simple"),
            pg.phraseto_tsquery("hello world"),
            pg.to_tsvector(Article.title, config="english"),
        )
        .where(
            Article.search_vec.ts_match(pg.websearch_to_tsquery("elephant"))
            & Article.search_vec.ts_match("dorm & room")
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
    art = Article.alias("a")
    q_row = pg.compile(
        pg.select(art).columns(
            pg.table_row(art),
            pg.row_to_json(art),
            pg.to_jsonb(art),
            pg.row_to_json(pg.table_row(Article)),
            pg.to_jsonb(art.title),
        )
    )
    assert "a" in q_row.sql
    assert "row_to_json(a)" in q_row.sql
    assert "to_jsonb(a)" in q_row.sql
    assert "row_to_json(article)" in q_row.sql
    assert "to_jsonb(a.title)" in q_row.sql


def test_tsvector_and_jsonpath_type_annotations_compile_in_ddl() -> None:
    assert Article.__pg_columns__["search_vec"].pg_type == "tsvector"
    assert Article.__pg_columns__["saved_query"].pg_type == "tsquery"
    assert Article.__pg_columns__["saved_path"].pg_type == "jsonpath"
    with pytest.raises(TypeError, match=r"Cannot compare|Comparing Expr"):
        _ = pg.lit(1) == None  # noqa: E711


def test_ltree_expression_operators_compile_cleanly() -> None:
    path = pg.cast(Article.title, "ltree")
    other = pg.cast(pg.lit("Top.Science"), "ltree")
    q = pg.compile(
        pg.select(Article)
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

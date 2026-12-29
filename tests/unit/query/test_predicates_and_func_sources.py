from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

import pgdorm as pgd
from pgdorm.enums import JoinKind, LateralJoinKind
from pgdorm.model import Int4
from pgdorm.query import (
    array_agg,
    avg,
    bool_and,
    bool_or,
    count,
    select_from_func,
    string_agg,
    ts_headline,
)
from pgdorm.query import max as pg_max
from pgdorm.query import min as pg_min
from pgdorm.query import sum as pg_sum
from pgdorm.query._internal import extract_coverage_cols
from tests.test_support.dorm import (
    CardPayment,
    Guest,
    GuestReview,
    Room,
    StageGuestFeed,
)
from tests.test_support.model_fixtures import ClickPayload, MemberProfile, ProfilePrefs


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestWithReviewsDto:
    guest_id: int
    first_name: str
    guest_review: list[GuestReview]


@dataclass(frozen=True, kw_only=True, slots=True)
class SeriesRow:
    n: int


@dataclass(frozen=True, kw_only=True, slots=True)
class OptRow:
    option_name: str
    option_value: str


def test_bare_bool_column_predicates_across_all_query_positions() -> None:
    # Select.where, Update.where, Delete.where, Select.having
    c_sel = pgd.compile(
        pgd.select(Guest)
        .columns(Guest.last_name, count(filter=Guest.extra_peanuts).alias("cnt"))
        .where(Guest.extra_peanuts, Guest.mud_bath_access)
        .group_by(Guest.last_name, Guest.marketing_opt_in)
        .having(Guest.marketing_opt_in)
    )
    assert "WHERE extra_peanuts AND mud_bath_access" in c_sel.sql
    assert "count(*) FILTER (WHERE extra_peanuts)" in c_sel.sql
    assert "HAVING marketing_opt_in" in c_sel.sql

    c_upd = pgd.compile(pgd.update(Guest).set(peanut_points=10).where(Guest.extra_peanuts))
    assert "WHERE extra_peanuts" in c_upd.sql

    c_del = pgd.compile(pgd.delete(Guest).where(Guest.marketing_opt_in))
    assert "WHERE marketing_opt_in" in c_del.sql

    # Join variants: table, unnest, semi/anti, lateral, include, asof, knn
    u = pgd.unnest(flag=[True, False]).as_("u")
    c_unnest_join = pgd.compile(
        pgd.select(Guest).columns(Guest.guest_id).join(u, on=Guest.extra_peanuts)
    )
    assert "JOIN unnest(" in c_unnest_join.sql
    assert "ON guest.extra_peanuts" in c_unnest_join.sql

    c_tbl_join = pgd.compile(
        pgd.select(Guest)
        .columns(Guest.guest_id)
        .left_join(GuestReview, on=GuestReview.featured)
        .semi_join(Room, on=Room.out_of_service, where=Room.out_of_service)
        .anti_join(
            Room.alias("r2"),
            on=Room.alias("r2").out_of_service,
            where=Room.alias("r2").out_of_service,
        )
    )
    assert "LEFT JOIN desk.guest_review ON guest_review.featured" in c_tbl_join.sql
    assert "EXISTS (" in c_tbl_join.sql
    assert "NOT EXISTS (" in c_tbl_join.sql

    lat = pgd.lateral(
        pgd.select(GuestReview)
        .columns(GuestReview.title)
        .order_by(GuestReview.guest_review_id.asc())
        .limit(1),
        alias="latest",
    )
    c_lat = pgd.compile(
        pgd.select(Guest).columns(Guest.guest_id).join_lateral(lat, on=Guest.extra_peanuts)
    )
    assert "ON guest.extra_peanuts" in c_lat.sql

    c_inc = pgd.compile(
        pgd.select(Guest)
        .include(
            pgd.include(
                GuestReview,
                on=GuestReview.featured,
                where=GuestReview.featured,
                order_by=pgd.func("lower", GuestReview.title),
            )
        )
        .into(GuestWithReviewsDto)
    )
    assert "guest_review.featured AND guest_review.featured" in c_inc.sql
    assert "ORDER BY lower(guest_review.title) ASC" in c_inc.sql

    c_asof = pgd.compile(
        pgd.select(Guest)
        .columns(Guest.guest_id)
        .asof_join(
            GuestReview,
            on_at=(Guest.created_at, GuestReview.created_at),
            where=GuestReview.featured,
            kind=LateralJoinKind.LEFT,
        )
        .allow_seq_scan(reason="unit test")
    )
    assert "guest_review.featured" in c_asof.sql

    c_knn = pgd.compile(
        pgd.select(Guest)
        .columns(Guest.guest_id)
        .knn_join(
            GuestReview,
            on_at=(Guest.created_at, GuestReview.created_at),
            k=2,
            where=GuestReview.featured,
        )
        .allow_seq_scan(reason="unit test")
    )
    assert "guest_review.featured" in c_knn.sql

    # Upsert partial conflict predicate with bare bool column
    c_oc = pgd.compile(
        pgd.insert(Guest)
        .values(Guest(email="a@dorm.test", first_name="Ada", last_name="Tusk"))
        .on_conflict_do_update(
            Guest.email,
            update_cols=(Guest.first_name,),
            where=Guest.extra_peanuts,
        )
    )
    assert "WHERE guest.extra_peanuts" in c_oc.sql

    # Merge.when_*(where=Col[bool]) across every WHEN clause
    c_merge = pgd.compile(
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            Guest.first_name.to(StageGuestFeed.first_name),
            where=Guest.extra_peanuts,
        )
        .when_matched_delete(where=Guest.mud_bath_access)
        .when_matched_do_nothing(where=Guest.reinforced_floor)
        .when_not_matched_insert(
            email=StageGuestFeed.email,
            first_name=StageGuestFeed.first_name,
            last_name=StageGuestFeed.last_name,
            where=StageGuestFeed.extra_peanuts,
        )
        .when_not_matched_do_nothing(where=StageGuestFeed.marketing_opt_in)
        .when_not_matched_by_source_update(
            Guest.peanut_points.to(pgd.lit(0)),
            where=Guest.marketing_opt_in,
        )
        .when_not_matched_by_source_delete(where=Guest.extra_peanuts)
        .when_not_matched_by_source_do_nothing(where=Guest.reinforced_floor)
    )
    assert "WHEN MATCHED AND" in c_merge.sql
    assert "WHEN NOT MATCHED AND" in c_merge.sql
    assert "WHEN NOT MATCHED BY SOURCE AND" in c_merge.sql

    # All aggregate filter= kwargs accept bare Col[bool]
    c_aggs = pgd.compile(
        pgd.select(Guest).columns(
            count(Guest.guest_id, filter=Guest.extra_peanuts),
            pg_sum(Guest.peanut_points, filter=Guest.extra_peanuts),
            avg(Guest.peanut_points, filter=Guest.extra_peanuts),
            pg_min(Guest.peanut_points, filter=Guest.extra_peanuts),
            pg_max(Guest.peanut_points, filter=Guest.extra_peanuts),
            array_agg(Guest.first_name, filter=Guest.extra_peanuts),
            string_agg(Guest.first_name, ",", filter=Guest.extra_peanuts),
            bool_and(Guest.marketing_opt_in, filter=Guest.extra_peanuts),
            bool_or(Guest.marketing_opt_in, filter=Guest.extra_peanuts),
        )
    )
    assert c_aggs.sql.count("FILTER (WHERE extra_peanuts)") == 9


def test_bare_bool_predicate_rejects_non_bool_columns_and_raw_values() -> None:
    bad_col: Any = Guest.guest_id
    bad_raw: Any = "guest_id = 1"
    with pytest.raises(TypeError, match="boolean"):
        pgd.select(Guest).where(bad_col)
    with pytest.raises(TypeError, match="typed"):
        pgd.select(Guest).where(bad_raw)
    with pytest.raises(TypeError, match="boolean"):
        pgd.select(Guest).having(bad_col)
    with pytest.raises(TypeError, match="boolean"):
        pgd.select(Guest).join(GuestReview, on=bad_col)
    with pytest.raises(TypeError, match="boolean"):
        pgd.update(Guest).set(peanut_points=1).where(bad_col)
    with pytest.raises(TypeError, match="boolean"):
        pgd.insert(Guest).on_conflict_do_update(
            Guest.email, update_cols=(Guest.first_name,), where=bad_col
        )
    with pytest.raises(TypeError, match="boolean"):
        pgd.merge(Guest).using(StageGuestFeed).on(Guest.email).when_matched_delete(where=bad_col)
    with pytest.raises(TypeError, match="boolean"):
        count(filter=bad_col)


def test_order_by_accepts_bare_expr_and_rejects_invalid_items() -> None:
    c_sel = pgd.compile(
        pgd.select(Guest)
        .columns(Guest.first_name, Guest.peanut_points)
        .order_by(Guest.peanut_points + 1, Guest.first_name, pgd.func("lower", Guest.last_name))
    )
    assert "ORDER BY peanut_points + $1 ASC, first_name ASC, lower(last_name) ASC" in c_sel.sql

    q1 = pgd.select(Guest).columns(Guest.first_name)
    q2 = pgd.select(Guest).columns(Guest.last_name)
    c_set = pgd.compile(pgd.union(q1, q2).order_by(pgd.func("lower", Guest.first_name)))
    assert "ORDER BY lower(first_name) ASC" in c_set.sql

    bad_item: Any = "first_name"
    with pytest.raises(pgd.errors.QueryBuildError, match=r"order_by\(\.\.\.\) expects OrderSpec"):
        pgd.select(Guest).order_by(bad_item)


def test_compiled_query_params_select_from_func_and_ts_headline() -> None:
    c_params = pgd.compile(
        pgd.select(Guest)
        .columns(Guest.first_name)
        .where(Guest.peanut_points >= 10, Guest.first_name == "Ada")
    )
    assert c_params.params == (10, "Ada")

    # Scalar SRF default projection + col() + where + order_by + limit + params
    gen = select_from_func(
        pgd.func("generate_series", pgd.lit(1, pg_type=Int4), pgd.lit(5, pg_type=Int4)), alias="n"
    )
    c_default = pgd.compile(gen)
    assert c_default.sql == "SELECT n.n\nFROM generate_series($1, $2) AS n"
    assert c_default.params == (1, 5)

    n_col = gen.col("n", int)
    c_filtered = pgd.compile(gen.columns(n_col).where(n_col > 2).order_by(n_col.desc()).limit(2))
    assert "FROM generate_series($1, $2) AS n" in c_filtered.sql
    assert "WHERE n.n > $3" in c_filtered.sql
    assert "ORDER BY n.n DESC" in c_filtered.sql
    assert "LIMIT $4" in c_filtered.sql
    assert c_filtered.params == (1, 5, 2, 2)

    # .into(RowModel) narrows AllTableCols on FuncSource cleanly
    c_into_series = pgd.compile(gen.into(SeriesRow))
    assert c_into_series.sql == "SELECT n.n\nFROM generate_series($1, $2) AS n"

    opt = select_from_func(
        pgd.func("pg_options_to_table", pgd.lit(["a=1"], pg_type=list[str])),
        alias="opt",
    )
    c_into_opt = pgd.compile(opt.into(OptRow))
    assert (
        c_into_opt.sql
        == "SELECT opt.option_name, opt.option_value\nFROM pg_options_to_table($1) AS opt"
    )

    # Typed col() + CTE wrapping + join onto FuncSource + subquery inside func_expr
    k_col = opt.col("option_name", str)
    c_opt_cols = pgd.compile(opt.columns(k_col, opt.col("option_value", str)).into(OptRow))
    assert "SELECT opt.option_name, opt.option_value" in c_opt_cols.sql

    gen_cte = pgd.cte("nums", gen)
    c_cte = pgd.compile(pgd.select(gen_cte).columns(gen_cte[n_col]))
    assert "WITH nums AS (" in c_cte.sql

    c_join_fn = pgd.compile(
        gen.columns(n_col, Guest.first_name).join(
            Guest, kind=JoinKind.INNER, on=(Guest.peanut_points == n_col)
        )
    )
    assert "JOIN desk.guest ON guest.peanut_points = n.n" in c_join_fn.sql

    max_pts = pgd.subquery(pgd.select(Guest).columns(pg_max(Guest.peanut_points)))
    sub_gen = select_from_func(
        pgd.func("generate_series", pgd.lit(1, pg_type=Int4), max_pts), alias="s"
    )
    c_sub_gen = pgd.compile(sub_gen)
    assert "SELECT max(guest.peanut_points)" in c_sub_gen.sql
    nn_cols, _ = extract_coverage_cols(sub_gen)
    assert any(tbl == "guest" for tbl, _ in nn_cols)

    # Error guards for select_from_func and FuncSelect.col
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires a pg\.func"):
        select_from_func(Guest.peanut_points + 1)
    bad_fn: Any = "generate_series(1, 5)"
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires a pg\.func"):
        select_from_func(bad_fn)
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty alias"):
        select_from_func(pgd.func("generate_series", 1, 5), alias="  ")
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty column name"):
        gen.col("  ", int)

    # ts_headline with all config/options combinations
    q_ts = pgd.fn.plainto_tsquery("mud spa", config="english")
    c_hl_full = pgd.compile(
        pgd.select(GuestReview).columns(
            ts_headline(
                GuestReview.body,
                q_ts,
                config="english",
                options="StartSel=<b>, StopSel=</b>",
            ).alias("snippet")
        )
    )
    assert (
        "ts_headline(cast($1 AS REGCONFIG), body, plainto_tsquery(cast($2 AS REGCONFIG), $3), $4)"
        in c_hl_full.sql
    )
    assert c_hl_full.params == ("english", "english", "mud spa", "StartSel=<b>, StopSel=</b>")

    c_hl_bare = pgd.compile(
        pgd.select(GuestReview).columns(
            ts_headline(GuestReview.body, pgd.fn.plainto_tsquery("mud"))
        )
    )
    assert "ts_headline(body, plainto_tsquery($1))" in c_hl_bare.sql


def test_update_set_guards_and_keyword_insert_values_with_sql_overrides() -> None:
    # Update.set rejects Patch positionally with crisp guidance + rejects arbitrary non-Assign
    patch = pgd.Patch(Guest, first_name="Updated")
    bad_patch: Any = patch
    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"Pass pg\.Patch\[T\] to `\.patch\(body\)`"
    ):
        pgd.update(Guest).set(bad_patch)
    bad_arg: Any = "first_name"
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Col\.to\(value\) assignments"):
        pgd.update(Guest).set(bad_arg)

    # Keyword-only Insert.values(...) without dummy Table(...) placeholders
    c_plain = pgd.compile(
        pgd.insert(Guest).values(email="kw@dorm.test", first_name="Ada", last_name="Tusk")
    )
    assert "INSERT INTO desk.guest (" in c_plain.sql
    assert "kw@dorm.test" in c_plain.params

    c_expr = pgd.compile(
        pgd.insert(Guest).values(
            email="expr@dorm.test",
            first_name=pgd.func("initcap", "ada"),
            last_name="Tusk",
            peanut_points=pgd.lit(10) + 5,
            pillow=pgd.UNSET,
        )
    )
    assert "initcap($2)" in c_expr.sql
    assert " + " in c_expr.sql
    assert c_expr.params[8:10] == (10, 5)

    # SQL expression override on typed jsonb (user-defined fn) + validated model + nullable None
    c_jsonb = pgd.compile(
        pgd.insert(MemberProfile).values(
            prefs=pgd.func("app.make_prefs", "dark", True),
            opt_prefs=None,
            payload=ClickPayload(target="hero"),
        )
    )
    assert "app.make_prefs(" in c_jsonb.sql
    assert c_jsonb.params[:2] == ("dark", True)
    assert None in c_jsonb.params

    # Validation still enforces typed pg.jsonb() for non-expression and non-nullable None values
    bad_payload: Any = {"kind": "unknown"}
    with pytest.raises(ValidationError):
        pgd.insert(MemberProfile).values(
            prefs=pgd.func("app.make_prefs", "dark"),
            payload=bad_payload,
        )
    none_payload: Any = None
    with pytest.raises(ValidationError):
        pgd.insert(MemberProfile).values(
            prefs=pgd.func("app.make_prefs", "dark"),
            payload=none_payload,
        )

    # Plain typed pg.jsonb() insert via keyword kwargs
    c_jsonb_plain = pgd.compile(
        pgd.insert(MemberProfile).values(
            prefs=ProfilePrefs(theme="ocean"),
            payload=ClickPayload(target="nav"),
        )
    )
    assert "INSERT INTO ext.member_profile (" in c_jsonb_plain.sql

    # STI fixed_variant automatically applied in keyword-only Insert.values(...)
    c_sti = pgd.compile(
        pgd.insert(CardPayment).values(
            booking_id=1,
            amount=Decimal("50.00"),
            paid_at=datetime(2026, 1, 1, tzinfo=UTC),
            card_last4="4242",
        )
    )
    assert "payment_method_type_id" in c_sti.sql

    # Combined with on_conflict_do_update(by_name=True)
    c_upsert = pgd.compile(
        pgd.insert(Guest)
        .on_conflict_do_update(Guest.email, by_name=True)
        .values(
            email="up@dorm.test",
            first_name=pgd.func("upper", "ada"),
            last_name="Tusk",
        )
    )
    assert "ON CONFLICT (email)" in c_upsert.sql
    assert "first_name = EXCLUDED.first_name" in c_upsert.sql

    # Validation errors on keyword-only Insert.values(...)
    with pytest.raises(pgd.errors.QueryBuildError, match="requires a row instance or at least one"):
        pgd.insert(Guest).values()
    with pytest.raises(pgd.errors.QueryBuildError, match="requires a source instance"):
        pgd.insert(Guest).values(by_name=True)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="requires by_name=True"):
        pgd.insert(Guest).values(exclude=("email",))  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="missing required cols"):
        pgd.insert(Guest).values(email="missing@dorm.test")
    with pytest.raises(pgd.errors.QueryBuildError, match="Unknown override column"):
        pgd.insert(Guest).values(nope=1)
    with pytest.raises(pgd.errors.QueryBuildError, match="generated column"):
        pgd.insert(Guest).values(
            email="g@dorm.test", first_name="A", last_name="B", full_name="A B"
        )

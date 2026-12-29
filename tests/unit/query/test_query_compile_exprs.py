import subprocess
import sys
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    GuestReview,
    Region,
    Room,
    RoomCategoryType,
)
from tests.unit.query.test_query_compile import JoinCovSample

_SHAPE_HASH_SNIPPET = """
import pgdorm as pgd

class T(pgd.Table, schema="public"):
    t_id: pgd.Col[int] = pgd.pk()

print(pgd.compile(pgd.select(T).where(T.t_id == 1)).shape_hash)
"""


def test_typed_window_frame_and_operator_precedence() -> None:
    q = pgd.select(Region).columns(
        pgd.fn.sum(Region.region_id)
        .over(
            order_by=[Region.region_id.asc()],
            frame=pgd.fn.rows_between(
                (2, pgd.enums.FrameOffsetDir.PRECEDING), (1, pgd.enums.FrameOffsetDir.FOLLOWING)
            ),
        )
        .alias("s1"),
        pgd.fn.sum(Region.region_id)
        .over(
            order_by=[Region.region_id.asc()],
            frame=pgd.fn.range_between(pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING),
        )
        .alias("s2"),
        pgd.fn.sum(Region.region_id)
        .over(
            order_by=[Region.region_id.asc()],
            frame=pgd.fn.groups_between(
                pgd.enums.FrameBoundKind.CURRENT_ROW, pgd.enums.FrameBoundKind.UNBOUNDED_FOLLOWING
            ),
        )
        .alias("s3"),
    )
    compiled = pgd.compile(q)
    assert "ROWS BETWEEN 2 PRECEDING AND 1 FOLLOWING" in compiled.sql
    assert "RANGE UNBOUNDED PRECEDING" in compiled.sql
    assert "GROUPS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING" in compiled.sql

    # Raw string frame is rejected as a SQL-injection vector
    raw_frame: Any = "ROWS UNBOUNDED PRECEDING) --"
    with pytest.raises(TypeError, match="WindowFrame"):
        pgd.fn.sum(Region.region_id).over(frame=raw_frame)

    bad_bound: Any = "raw_sql"
    with pytest.raises(TypeError, match="FrameBoundKind"):
        pgd.fn.sum(Region.region_id).over(frame=pgt.WindowFrame(start=bad_bound))

    bad_offset: Any = (-1, pgd.enums.FrameOffsetDir.PRECEDING)
    with pytest.raises(ValueError, match="non-negative integer"):
        pgd.fn.sum(Region.region_id).over(frame=pgt.WindowFrame(start=bad_offset))

    bad_dir: Any = (1, "sideways")
    with pytest.raises(TypeError, match="FrameOffsetDir"):
        pgd.fn.sum(Region.region_id).over(frame=pgt.WindowFrame(start=bad_dir))

    # Non-associative comparison parenthesization (O6)
    chained = pgd.compile(pgd.select(Region).where((Region.region_id == 1) == True))  # noqa: E712 — tests explicit == True on boolean Expr
    assert "(region_id = $1) = $2" in chained.sql


def test_sum_of_int4_is_typed_as_int8() -> None:
    compiled = pgd.compile(
        pgd.select(Room)
        .columns(pgd.fn.sum(Room.max_weight_kg).alias("total"))
        .having(pgd.fn.sum(Room.max_weight_kg) > 5_000_000_000)
    )
    assert compiled.param_types[-1] == "BIGINT"
    # sum(int8) -> numeric; sum(Expr) preserves/widens correctly
    big_sum = pgd.compile(
        pgd.select(Region)
        .columns(pgd.fn.sum(Region.region_id))
        .having(pgd.fn.sum(Region.region_id) > 1)
    )
    assert big_sum.param_types[-1] == "NUMERIC"


def test_numeric_binds_values_beyond_28_significant_digits() -> None:
    compiled = pgd.compile(pgd.select(GuestReview).where(GuestReview.score == Decimal(10**30)))
    assert compiled.param_types == ("NUMERIC",)


def test_shape_hash_is_stable_across_processes() -> None:
    hashes = {
        subprocess.run(
            [sys.executable, "-c", _SHAPE_HASH_SNIPPET],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for _ in range(3)
    }
    assert len(hashes) == 1, hashes
    # Pre-resolved PgType on every Col unifies SQL/canonical/OID vocabularies
    rt = Region.region_id.pg_type_info
    assert rt.sql == "BIGINT"
    assert rt.canonical == "bigint"
    assert rt.oid == 20


def test_on_conflict_do_update_compile_and_guardrails() -> None:

    q1 = pgd.compile(
        pgd.insert(Guest)
        .values(Guest(email="a@herd.org", first_name="Alpha", last_name="Herd", peanut_points=5))
        .on_conflict_do_update(
            Guest.email,
            update_cols=(Guest.first_name,),
            peanut_points=pgd.excluded(Guest.peanut_points),
            where=Guest.peanut_points < 100,
        )
        .returning(Guest)
    )
    assert "ON CONFLICT (email) DO UPDATE SET\n" in q1.sql
    assert "first_name = EXCLUDED.first_name" in q1.sql
    assert "peanut_points = EXCLUDED.peanut_points" in q1.sql
    assert "WHERE guest.peanut_points < $" in q1.sql

    # Single-column DO UPDATE + UNSET skip + InsertMany ON CONFLICT DO NOTHING / DO SELECT
    q_single = pgd.compile(
        pgd.insert(Guest)
        .values(Guest(email="a@herd.org", first_name="Alpha", last_name="Herd", peanut_points=5))
        .on_conflict_do_update(Guest.email, first_name="Fixed", peanut_points=pgd.UNSET)
    )
    assert "ON CONFLICT (email) DO UPDATE SET first_name = $" in q_single.sql

    q_many_dn = pgd.compile(
        pgd.insert_many(
            Guest, [Guest(email="a@herd.org", first_name="L", last_name="Herd", peanut_points=1)]
        ).on_conflict_do_nothing(Guest.email)
    )
    assert "ON CONFLICT (email) DO NOTHING" in q_many_dn.sql

    q_many_ds = pgd.compile(
        pgd.insert_many(
            Guest, [Guest(email="a@herd.org", first_name="L", last_name="Herd", peanut_points=1)]
        )
        .on_conflict_do_select(Guest.email, for_lock=pgd.enums.RowLockMode.UPDATE)
        .returning(Guest.guest_id)
    )
    assert "ON CONFLICT (email) DO SELECT FOR UPDATE" in q_many_ds.sql
    assert q_many_ds.requires_pg19

    # Guardrails
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one conflict target"):
        pgd.insert(Guest).on_conflict_do_update(first_name="x")
    with pytest.raises(pgd.errors.QueryBuildError, match="Unknown column"):
        pgd.insert(Guest).on_conflict_do_update(Guest.email, update_cols=(Region.name,))
    with pytest.raises(pgd.errors.QueryBuildError, match="Unknown columns"):
        pgd.insert(Guest).on_conflict_do_update(Guest.email, bogus=1)
    with pytest.raises(pgd.errors.QueryBuildError, match="generated column"):
        pgd.insert(Guest).on_conflict_do_update(Guest.email, full_name=1)
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one column assignment"):
        pgd.insert(Guest).on_conflict_do_update(Guest.email, first_name=pgd.UNSET)


def test_open_expression_algebra_compile_precedence_and_guardrails() -> None:

    # Precedence: (n + 1) * 2 keeps parens; n + 2 * 3 omits them; n - (n - 1) keeps parens
    q_math = pgd.compile(
        pgd.select(Guest).columns(
            ((Guest.peanut_points + 1) * 2).alias("m1"),
            (Guest.peanut_points + Guest.peanut_points * 3).alias("m2"),
            (Guest.peanut_points / 2 % 3).alias("m3"),
            (Guest.peanut_points - (Guest.peanut_points - 1)).alias("m4"),
            Guest.first_name.concat("!").collate("C").alias("c_name"),
            Guest.created_at.at_time_zone("UTC").alias("ts_utc"),
            Guest.created_at.at_time_zone(pgd.lit("Europe/Berlin")).alias("ts_ber"),
            pgd.case(
                (Guest.peanut_points > 10, "hi"), (Guest.peanut_points > 0, "mid"), else_="low"
            ).alias("tier"),
            pgd.case((Guest.peanut_points > 0, 1)).alias("flag"),
        )
    )
    assert "(peanut_points + $1) * $2" in q_math.sql
    assert "peanut_points + peanut_points * $3" in q_math.sql
    assert "cast((cast(peanut_points / $4 AS NUMERIC) % $5 + $6) % $7 AS BIGINT)" in q_math.sql
    assert "peanut_points - (peanut_points - $8)" in q_math.sql
    assert 'COLLATE "C"' in q_math.sql
    assert "AT TIME ZONE" in q_math.sql
    assert "CASE WHEN" in q_math.sql
    assert "ELSE" in q_math.sql

    # Predicates: between, is_true/false, ne_all, and subqueries
    sub = pgd.select(Room).columns(Room.room_id).where(Room.room_id == Guest.peanut_points)
    q_pred = pgd.compile(
        pgd.select(Guest).where(
            Guest.peanut_points.between(1, 10)
            & Guest.peanut_points.not_between(20, 30)
            & Guest.marketing_opt_in.is_true()
            & Guest.marketing_opt_in.is_false()
            & Guest.marketing_opt_in.is_not_true()
            & Guest.marketing_opt_in.is_not_false()
            & Guest.peanut_points.ne_all([1, 2])
            & pgd.exists(sub)
            & pgd.not_exists(sub)
            & pgd.in_subquery(Guest.peanut_points, sub)
            & pgd.not_in_subquery(Guest.peanut_points + 1, sub)
            & (
                Guest.peanut_points
                > pgd.subquery(pgd.select(Room).columns(pgd.fn.max(Room.room_id)))
            )
        )
    )
    for frag in (
        "BETWEEN",
        "NOT BETWEEN",
        "IS TRUE",
        "IS FALSE",
        "IS NOT TRUE",
        "IS NOT FALSE",
        "<> ALL(",
        "EXISTS (",
        "NOT EXISTS (",
        " IN (",
        " NOT IN (",
    ):
        assert frag in q_pred.sql, (frag, q_pred.sql)

    with pytest.raises(ValueError, match="at least one"):
        pgd.case()
    with pytest.raises(ValueError, match="collation"):
        Guest.first_name.collate("")


def test_merge_target_validation_and_unnest_select_sources() -> None:

    with pytest.raises(pgd.errors.QueryBuildError, match="at least one column mapping"):
        pgd.merge(Guest).when_matched_update()
    with pytest.raises(pgd.errors.QueryBuildError, match="Unknown target column"):
        pgd.merge(Guest).when_matched_update(typo=Guest.peanut_points)
    with pytest.raises(pgd.errors.QueryBuildError, match="generated column"):
        pgd.merge(Guest).when_not_matched_insert(full_name=Guest.peanut_points)
    with pytest.raises(pgd.errors.QueryBuildError, match="at least 1 row"):
        pgd.merge(Guest).using_rows([])

    c1 = pgd.compile(
        pgd.merge(Guest)
        .using_rows([Guest(email="a@herd.org", first_name="A", last_name="Herd", peanut_points=1)])
        .on(Guest.email)
        .when_matched_update(peanut_points=Guest.peanut_points)
        .when_not_matched_insert(email=Guest.email, peanut_points=Guest.peanut_points)
    )
    c2 = pgd.compile(
        pgd.merge(Guest)
        .using_rows(
            [
                Guest(email="a@herd.org", first_name="A", last_name="Herd", peanut_points=1),
                Guest(email="b@herd.org", first_name="B", last_name="Herd", peanut_points=2),
            ]
        )
        .on(Guest.email)
        .when_matched_update(peanut_points=Guest.peanut_points)
        .when_not_matched_insert(email=Guest.email, peanut_points=Guest.peanut_points)
    )
    assert "FROM unnest(" in c1.sql
    assert c1.cacheable
    assert c1.shape_hash == c2.shape_hash


def test_currval_in_update_on_conflict_and_merge() -> None:
    upd_kw = pgd.compile(
        pgd.update(Room)
        .set(dormitory_id=pgd.fn.currval(Dormitory.dormitory_id))
        .where(Room.room_id == 7)
    )
    assert (
        "SET dormitory_id = currval(pg_get_serial_sequence('core.dormitory', 'dormitory_id'))"
        in upd_kw.sql
    )
    assert upd_kw.param_types == ("BIGINT",)

    upd_assign = pgd.compile(
        pgd.update(Room)
        .set(Room.dormitory_id.to(pgd.fn.currval(Dormitory.dormitory_id)))
        .where(Room.room_id == 7)
    )
    assert upd_assign.sql == upd_kw.sql

    oc_stmt = (
        pgd.insert(Room)
        .values(
            Room(
                dormitory_id=1,
                number="101",
                room_category_type_id=RoomCategoryType.BUNK,
                floor=1,
                max_weight_kg=5000,
                max_guests=2,
            )
        )
        .on_conflict_do_update(
            Room.room_id,
            dormitory_id=pgd.fn.currval(Dormitory.dormitory_id),
        )
    )
    oc_compiled = pgd.compile(oc_stmt)
    assert (
        "dormitory_id = currval(pg_get_serial_sequence('core.dormitory', 'dormitory_id'))"
        in oc_compiled.sql
    )

    mrg_compiled = pgd.compile(
        pgd.merge(Room)
        .using(Room)
        .on(Room.room_id)
        .when_matched_update(Room.dormitory_id.to(pgd.fn.currval(Dormitory.dormitory_id)))
        .when_not_matched_insert(
            Room.dormitory_id.to(pgd.fn.currval(Dormitory.dormitory_id)),
            Room.number.to(Room.number),
            Room.room_category_type_id.to(Room.room_category_type_id),
            Room.floor.to(Room.floor),
            Room.max_weight_kg.to(Room.max_weight_kg),
            Room.max_guests.to(Room.max_guests),
        )
        .when_not_matched_by_source_update(
            Room.dormitory_id.to(pgd.fn.currval(Dormitory.dormitory_id)),
            where=Room.floor == 1,
        )
    )
    assert (
        mrg_compiled.sql.count("currval(pg_get_serial_sequence('core.dormitory', 'dormitory_id'))")
        == 3
    )

    # Kwarg path on Merge with CurrvalRef
    mrg_kw_fn: Any = pgd.merge(Room).using(Room).on(Room.room_id).when_matched_update
    mrg_kw = pgd.compile(mrg_kw_fn(dormitory_id=pgd.fn.currval(Dormitory.dormitory_id)))
    assert "currval(pg_get_serial_sequence('core.dormitory', 'dormitory_id'))" in mrg_kw.sql

    # search_path fallback when target table has no explicit schema
    upd_sp = pgd.compile(
        pgd.update(Room)
        .set(dormitory_id=pgd.fn.currval(JoinCovSample.extra_id))
        .where(Room.room_id == 1),
        search_path="custom_sp",
    )
    assert "currval(pg_get_serial_sequence('custom_sp.join_cov_sample', 'extra_id'))" in upd_sp.sql


def test_writer_precedence_expr_cache_collate_and_inline_unary() -> None:
    import importlib
    from datetime import timedelta

    from pgdorm.model import LitNode, UnaryOpNode

    sql_writer_cls = importlib.import_module("pgdorm.query._compile._writer").SqlWriter

    # 1. Right-hand non-associative binary ops preserve required parentheses
    q_rhs = pgd.compile(
        pgd.select(Guest).columns(
            (Guest.peanut_points - (Guest.peanut_points + 1)).alias("sub_add"),
            (Guest.peanut_points / (Guest.peanut_points * 2)).alias("div_mul"),
            (Guest.peanut_points + (Guest.peanut_points + 1)).alias("add_add"),
        )
    )
    assert "peanut_points - (peanut_points + $1) AS sub_add" in q_rhs.sql
    assert "cast(peanut_points / (peanut_points * $2) AS NUMERIC) AS div_mul" in q_rhs.sql
    assert "peanut_points + (peanut_points + $3) AS add_add" in q_rhs.sql

    # 2. GROUP BY expr_cache wraps compound cached expressions when reused inside higher precedence
    pts_plus = Guest.peanut_points + 1
    q_gb_hit = pgd.compile(
        pgd.select(Guest)
        .columns(pts_plus.alias("s"), (pts_plus * 2).alias("s2"))
        .group_by(pts_plus)
    )
    assert "SELECT peanut_points + $1 AS s, (peanut_points + $1) * $2 AS s2" in q_gb_hit.sql
    assert "GROUP BY peanut_points + $1" in q_gb_hit.sql

    q_gb_miss = pgd.compile(
        pgd.select(Guest)
        .columns((pts_plus * 2).alias("s2"), pts_plus.alias("s"))
        .group_by(pts_plus)
    )
    assert "SELECT (peanut_points + $1) * $2 AS s2, peanut_points + $1 AS s" in q_gb_miss.sql
    assert "GROUP BY peanut_points + $1" in q_gb_miss.sql

    fn_cached = pgd.fn.coalesce(Guest.peanut_points, 0)
    q_gb_fn = pgd.compile(
        pgd.select(Guest)
        .columns(fn_cached.alias("c"), (fn_cached * 2).alias("c2"))
        .group_by(fn_cached)
    )
    assert "SELECT coalesce(peanut_points, $1) AS c, coalesce(peanut_points, $1) * $2 AS c2" in (
        q_gb_fn.sql
    )

    # Cached BoolCombineNode and UnaryOpNode inside GROUP BY / HAVING
    bool_gb = (Guest.peanut_points > 0) | (Guest.peanut_points < -1)
    q_gb_bool = pgd.compile(
        pgd.select(Guest)
        .columns(bool_gb.alias("b"), (~Guest.marketing_opt_in).alias("neg"))
        .group_by(bool_gb, ~Guest.marketing_opt_in)
        .having(bool_gb & (~Guest.marketing_opt_in))
    )
    assert "HAVING (peanut_points > $1 OR peanut_points < $2) AND NOT (marketing_opt_in)" in (
        q_gb_bool.sql
    )

    # 3. Non-associative IS NULL / IS BOOL / IS DISTINCT / = ANY / IN subquery parenthesization
    sub_bool = pgd.select(Guest).columns(Guest.marketing_opt_in)
    q_preds = pgd.compile(
        pgd.select(Guest).where(
            Guest.email.is_null().is_false()
            & (Guest.peanut_points.in_any([1, 2]) == True)  # noqa: E712 — tests = ANY() == True precedence
            & pgd.in_subquery(Guest.peanut_points == 1, sub_bool)
        )
    )
    assert "(email IS NULL) IS FALSE" in q_preds.sql
    assert "(peanut_points = ANY($1)) = $2" in q_preds.sql
    assert "(peanut_points = $3) IN (" in q_preds.sql

    # 4. COLLATE handles already-quoted ICU tags and schema-qualified collations + AT TIME ZONE prec
    q_col = pgd.compile(
        pgd.select(Guest).columns(
            Guest.first_name.collate('"en-US-x-icu"').alias("icu"),
            Guest.first_name.collate("core.ci_name").alias("qual"),
            (Guest.created_at.at_time_zone("UTC") + timedelta(hours=1)).alias("tz_plus"),
        )
    )
    assert 'first_name COLLATE "en-US-x-icu" AS icu' in q_col.sql
    assert "first_name COLLATE core.ci_name AS qual" in q_col.sql
    assert "(created_at AT TIME ZONE $1) + $2 AS tz_plus" in q_col.sql

    # 5. Inline unary minus on negative literal avoids emitting PostgreSQL `--` line comment
    w_inline = sql_writer_cls(inline_literals=True)
    assert w_inline.render_expr(UnaryOpNode(op="-", operand=LitNode(value=-5, is_inline=True))) == (
        "-(-5)"
    )

    # 6. Two-predicate DML WHERE wraps OR operand in parentheses to preserve AND > OR precedence
    q_dml_or = pgd.compile(
        pgd.update(Guest)
        .set(first_name="Updated")
        .where(Guest.guest_id == 1, (Guest.first_name == "a") | (Guest.first_name == "b"))
    )
    assert "AND (first_name = $3 OR first_name = $4)" in q_dml_or.sql

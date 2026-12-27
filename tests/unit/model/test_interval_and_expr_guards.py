"""Unit tests for Interval, PgInfinity, expression guards, LIKE helpers, and copy.replace."""

import copy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, NewType, cast

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.model import resolve_pg_type
from tests.test_support.dorm import (
    CleaningTask,
    DoorEvent,
    FrontDeskNote,
    Guest,
    Room,
    Task,
    TaskKindType,
)

pytestmark = pytest.mark.unit


class _LegacyStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


_GuestCode = NewType("_GuestCode", str)


def test_interval_construction_bounds_and_timedelta_conversion() -> None:
    iv = pgd.Interval(months=2, days=15, microseconds=500_000)
    assert (iv.months, iv.days, iv.microseconds) == (2, 15, 500_000)
    assert pgd.Interval() == pgd.Interval(months=0, days=0, microseconds=0)

    td = timedelta(days=3, seconds=4, microseconds=500)
    from_td = pgd.Interval.from_timedelta(td)
    assert from_td == pgd.Interval(days=3, microseconds=4_000_500)
    assert from_td.to_timedelta() == td

    with pytest.raises(ValueError, match="month-bearing"):
        iv.to_timedelta()

    with pytest.raises(TypeError, match="must be an int"):
        pgd.Interval(months=True)
    with pytest.raises(TypeError, match="must be an int"):
        pgd.Interval(days=cast(int, 1.5))
    with pytest.raises(OverflowError, match="months"):
        pgd.Interval(months=2**31)
    with pytest.raises(OverflowError, match="days"):
        pgd.Interval(days=-(2**31) - 1)
    with pytest.raises(OverflowError, match="microseconds"):
        pgd.Interval(microseconds=2**63)

    assert timedelta(days=1) < pgd.enums.PgInfinity.POSITIVE
    assert timedelta(days=1) > pgd.enums.PgInfinity.NEGATIVE


def test_pg_infinity_newtype_and_custom_enum_type_resolution() -> None:
    inf_dt = resolve_pg_type(datetime | pgd.enums.PgInfinity, col_origin=pgd.Col)
    assert inf_dt.pg_type == "timestamptz"
    assert inf_dt.allows_infinity is True
    assert inf_dt.nullable is False

    inf_opt = resolve_pg_type(date | pgd.enums.PgInfinity | None, col_origin=pgd.Col)
    assert inf_opt.pg_type == "date"
    assert inf_opt.allows_infinity is True
    assert inf_opt.nullable is True

    with pytest.raises(TypeError, match="single temporal type"):
        resolve_pg_type(date | datetime | pgd.enums.PgInfinity, col_origin=pgd.Col)
    with pytest.raises(TypeError, match="only supported with date/datetime"):
        resolve_pg_type(int | pgd.enums.PgInfinity, col_origin=pgd.Col)

    nt_resolved = resolve_pg_type(_GuestCode, col_origin=pgd.Col)
    assert nt_resolved.pg_type == "text"

    enum_custom = resolve_pg_type(
        Annotated[_LegacyStatus, pgd.CustomType("legacy_status")], col_origin=pgd.Col
    )
    assert enum_custom.pg_type == "custom:legacy_status"
    assert enum_custom.enum_type is _LegacyStatus


def test_bool_and_null_operand_guards_on_columns_and_expressions() -> None:
    with pytest.raises(TypeError, match="Boolean truth value"):
        bool(Guest.email)
    with pytest.raises(TypeError, match="Boolean truth value"):
        bool(Guest.peanut_points > 0)
    with pytest.raises(TypeError, match="Boolean truth value"):
        bool(pgd.lit(1))

    null_lit = pgd.lit(None)
    for bad in (None, null_lit):
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.peanut_points < cast(int, bad)
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.peanut_points <= cast(int, bad)
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.peanut_points > cast(int, bad)
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.peanut_points >= cast(int, bad)
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.peanut_points.between(cast(int, bad), 10)
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.peanut_points.not_between(1, cast(int, bad))
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.first_name.like(cast(str, bad))
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.first_name.ilike(cast(str, bad))
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.first_name.not_like(cast(str, bad))
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.first_name.not_ilike(cast(str, bad))
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.first_name.regex(cast(str, bad))
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.first_name.iregex(cast(str, bad))
        with pytest.raises(TypeError, match="SQL NULL / None"):
            _ = Guest.first_name.startswith(cast(str, bad))
        with pytest.raises(TypeError, match="forbids None in literal values"):
            _ = Guest.first_name.in_any([cast(str, bad)])
        with pytest.raises(TypeError, match="forbids None in literal values"):
            _ = Guest.first_name.ne_all([cast(str, bad)])

    for bare in ("abc", b"abc", bytearray(b"abc"), memoryview(b"abc")):
        with pytest.raises(TypeError, match="not a bare"):
            Guest.first_name.in_any(cast(list[str], bare))
        with pytest.raises(TypeError, match="not a bare"):
            Guest.first_name.ne_all(cast(list[str], bare))

    with pytest.raises(TypeError, match="expects a sequence"):
        Guest.first_name.in_any(cast(list[str], 42))


def test_floored_modulo_escape_like_string_matching_and_repr() -> None:
    sql_int = pgd.compile(pgd.select(Guest).columns(Guest.peanut_points % 3)).sql
    assert "%" in sql_int
    assert "AS BIGINT" in sql_int

    sql_rmod = pgd.compile(pgd.select(Guest).columns(10 % Guest.peanut_points)).sql
    assert "%" in sql_rmod
    assert "AS BIGINT" in sql_rmod

    sql_float = pgd.compile(pgd.select(DoorEvent).columns(DoorEvent.weight_kg % 2.5)).sql
    assert "floor(" in sql_float

    sql_dec = pgd.compile(pgd.select(DoorEvent).columns(DoorEvent.tariff_eur % Decimal("1.50"))).sql
    assert "%" in sql_dec

    assert pgd.escape_like(r"100%_a\b") == r"100\%\_a\\b"
    assert pgd.escape_like("50%!x", escape="!") == "50!%!!x"
    with pytest.raises(TypeError, match="expects str"):
        pgd.escape_like(cast(str, 123))
    with pytest.raises(ValueError, match="single character"):
        pgd.escape_like("abc", escape="!!")

    sw = pgd.compile(pgd.select(Guest).where(Guest.first_name.startswith("100%_")))
    assert "LIKE" in sw.sql
    assert "ESCAPE" in sw.sql
    ew = pgd.compile(
        pgd.select(Guest).where(Guest.first_name.endswith("vip", case_sensitive=False))
    )
    assert "ILIKE" in ew.sql
    assert "ESCAPE" in ew.sql
    ct = pgd.compile(pgd.select(Guest).where(Guest.first_name.contains("a_b")))
    assert "LIKE" in ct.sql
    assert "ESCAPE" in ct.sql

    # Untyped expression .contains(str) routes to LIKE; array .contains(list) keeps @>.
    untyped_expr = pgd.func("coalesce", Guest.first_name, "x")
    assert "LIKE" in pgd.compile(pgd.select(Guest).where(untyped_expr.contains("a"))).sql
    assert "@>" in pgd.compile(pgd.select(Room).where(Room.amenities.contains(["ramp"]))).sql

    with pytest.raises(TypeError, match="expects a str substring"):
        Guest.first_name.startswith(cast(str, 99))
    with pytest.raises(TypeError, match="case_sensitive"):
        Guest.first_name.startswith("a", case_sensitive=cast(bool, "yes"))

    assert "guest.email" in repr(Guest.email)
    assert "Expr(" in repr(Guest.peanut_points > 5)


def test_copy_replace_col_set_partition_bounds_setting_and_role_required_settings() -> None:
    note = FrontDeskNote(dormitory_id=1, message="before")
    object.__setattr__(note, "_pg_xmin", 777)
    cloned = copy.replace(note, message="after")
    assert cloned.message == "after"
    assert cloned.dormitory_id == 1
    assert cloned._pg_xmin == 777

    guest = Guest(email="a@b.org", first_name="A", last_name="B")
    phone_bit = Guest.__pg_col_bits__["phone"]
    assert not (guest._pg_supplied_mask & phone_bit)
    guest.phone = "+351-555"
    assert guest._pg_supplied_mask & phone_bit
    assert not (guest._pg_omitted_mask & phone_bit)

    with pytest.raises(ValueError, match="generated column"):
        guest.full_name = "illegal"
    with pytest.raises(ValueError, match="generated column"):
        copy.replace(cast(Any, guest), full_name="illegal")
    with pytest.raises(TypeError, match="unexpected keyword"):
        copy.replace(cast(Any, guest), nonexistent_col="x")

    # STI variant replacement enforces discriminator and rejects variant-only slots on root.
    ct = CleaningTask(room_id=1, summary="clean")
    ct2 = copy.replace(ct, summary="deep clean")
    assert ct2.summary == "deep clean"
    with pytest.raises(ValueError, match="requires task_kind_type_id"):
        copy.replace(cast(Any, ct), task_kind_type_id=TaskKindType.MAINTENANCE)
    root_task = cast(Any, Task)(task_kind_type_id=TaskKindType.CLEANING, room_id=1, summary="root")
    assert copy.replace(root_task, summary="root2").summary == "root2"
    with pytest.raises(TypeError, match="variant-only column"):
        copy.replace(root_task, extra_towels=4)

    # PartitionBounds rejects naive datetimes unless allow_naive=True.
    naive_a = datetime(2026, 1, 1)
    naive_b = datetime(2026, 2, 1)
    with pytest.raises(ValueError, match="timezone-aware"):
        pgd.PartitionBounds.range(naive_a, naive_b)
    with pytest.raises(ValueError, match="timezone-aware"):
        pgd.PartitionBounds.list(naive_a)
    ok_naive = pgd.PartitionBounds.range(naive_a, naive_b, allow_naive=True)
    naive_sql, _ = ok_naive.to_sql()
    assert naive_sql is not None
    assert "2026-01-01" in naive_sql
    ok_utc = pgd.PartitionBounds.range(
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 2, 1, tzinfo=UTC),
    )
    utc_sql, _ = ok_utc.to_sql()
    assert utc_sql is not None
    assert "+00:00" in utc_sql

    # Setting.current() defaults to empty_as_null=True and Role.require_settings validates inputs.
    tenant = pgd.setting("app.tenant_id", int)
    assert "nullif(" in pgd.compile(pgd.select_expr(tenant.current())).sql.lower()
    raw_cur = pgd.compile(pgd.select_expr(tenant.current(empty_as_null=False))).sql.lower()
    assert "nullif(" not in raw_cur

    role = pgd.Role("app_user").require_settings(tenant, tenant)
    assert role.required_settings == (tenant,)
    with pytest.raises(TypeError, match="trailing comma"):
        pgd.Role("app_user", required_settings=cast(tuple[pgt.Setting[int], ...], tenant))
    with pytest.raises(TypeError, match=r"pg\.Setting instances"):
        pgd.Role("app_user", required_settings=cast(tuple[pgt.Setting[int], ...], ("bad",)))


def test_array_mutation_methods_sql_params_and_guards() -> None:
    # All 5 typed array mutation methods compile with parameterized O(1) SQL shapes.
    q_app = pgd.compile(
        pgd.update(Room)
        .where(Room.room_id == 1)
        .set(amenities=Room.amenities.array_append("mud_spa"))
    )
    assert "array_append(" in q_app.sql
    assert q_app.params == ("mud_spa", 1)
    assert (
        pgd.compile(
            pgd.update(Room)
            .where(Room.room_id == 2)
            .set(amenities=Room.amenities.array_append("x"))
        ).shape_hash
        == q_app.shape_hash
    )

    q_pre = pgd.compile(pgd.select_expr(Room.amenities.array_prepend("featured")))
    assert "array_prepend($1, amenities)" in q_pre.sql
    assert q_pre.params == ("featured",)

    q_cat = pgd.compile(pgd.select_expr(Room.amenities.array_cat(["wifi", "ramp"])))
    assert "array_cat(amenities, $1)" in q_cat.sql
    assert q_cat.params == (["wifi", "ramp"],)

    q_rem = pgd.compile(pgd.select_expr(Room.amenities.array_remove("draft")))
    assert "array_remove(amenities, $1)" in q_rem.sql
    assert q_rem.params == ("draft",)

    q_rep = pgd.compile(pgd.select_expr(Room.amenities.array_replace("old", "new")))
    assert "array_replace(amenities, $1, $2)" in q_rep.sql
    assert q_rep.params == ("old", "new")

    # Chaining preserves pg_type = "text[]"; Expr/Col/ParamRef/subquery operands all work.
    chained = (
        Room.amenities.array_append(Guest.first_name)
        .array_prepend(Guest.last_name.collate("C"))
        .array_cat(Room.amenities)
        .array_cat(Room.amenities.array_remove(pgd.param("drop_tag", str)))
    )
    assert chained._pg_type == "text[]"
    q_chain = pgd.compile(
        pgd.select(Room).join(Guest, on=Room.room_id == Guest.guest_id).columns(chained)
    )
    assert "array_cat(" in q_chain.sql
    assert "array_prepend(" in q_chain.sql
    assert "array_remove(" in q_chain.sql

    # Prepared query with typed param slots.
    prep = pgd.prepare(
        pgd.update(Room)
        .where(Room.room_id == pgd.param("rid", int))
        .set(amenities=Room.amenities.array_cat(pgd.param("extra", list[str])))
    )
    assert "array_cat(amenities, $1)" in prep.sql

    # Subquery carrier recompile works for both array_cat and scalar-element ops.
    sub_name = pgd.subquery(pgd.select(Guest).columns(Guest.first_name).limit(1))
    sub_arr = pgd.subquery(pgd.select(Room).columns(Room.amenities).limit(1))
    e_sub_app = Room.amenities.array_append(cast(Any, sub_name))
    e_sub_pre = Room.amenities.array_prepend(cast(Any, sub_name))
    e_sub_cat = Room.amenities.array_cat(cast(Any, sub_arr))
    for expr in (e_sub_app, e_sub_pre, e_sub_cat):
        assert pgd.compile(pgd.select(Room).columns(expr), search_path="tenant_a").sql

    # Untyped array expression (pg_type=None) infers element/array types cleanly.
    untyped: Any = pgd.func("coalesce", Room.amenities, Room.amenities)
    assert "array_append(" in pgd.compile(pgd.select_expr(untyped.array_append("x"))).sql
    assert "array_cat(" in pgd.compile(pgd.select_expr(untyped.array_cat(["a"]))).sql
    assert "array_cat(" in pgd.compile(pgd.select_expr(untyped.array_cat([]))).sql
    from pgdorm import typing as pgt

    with pytest.raises(TypeError, match="explicit Python or PG type"):
        untyped.array_append(pgt.UntypedParamRef(name="p"))
    with pytest.raises(TypeError, match="explicit Python or PG type"):
        untyped.array_cat(pgt.UntypedParamRef(name="p"))

    # Guardrails: non-array column, NULL operands, bare str in array_cat, Setting operands.
    with pytest.raises(TypeError, match="requires an array expression"):
        cast(Any, Guest.first_name).array_append("x")
    with pytest.raises(TypeError, match="SQL NULL / None"):
        Room.amenities.array_append(cast(Any, None))
    with pytest.raises(TypeError, match="SQL NULL / None"):
        Room.amenities.array_cat(cast(Any, None))
    with pytest.raises(TypeError, match="SQL NULL / None"):
        Room.amenities.array_cat(cast(Any, ["ok", None]))
    with pytest.raises(TypeError, match="expects a sequence or array expression"):
        Room.amenities.array_cat(cast(Any, "oops"))
    with pytest.raises(TypeError, match="expects a sequence or array expression"):
        Room.amenities.array_cat(cast(Any, 123))
    with pytest.raises(TypeError, match="Setting"):
        Room.amenities.array_append(cast(Any, pgd.setting("app.tag", str)))


def test_pep750_template_helpers_sql_escaping_and_guards() -> None:
    # concat_template: static segments become bound $N::text params, NEVER raw SQL.
    label = pgd.concat_template(t"{Guest.first_name} {Guest.last_name} ({Guest.email})")
    q_label = pgd.compile(pgd.select(Guest).columns(label))
    assert "concat(" in q_label.sql
    assert q_label.params == (" ", " (", ")")

    # Scalar, None, Enum, Expr, ParamRef, empty template, and subquery carrier support.
    from tests.test_support.dorm import LoyaltyTierType

    none_val: str | None = None
    mixed = pgd.concat_template(
        t"tier={LoyaltyTierType.GOLD};pts={Guest.peanut_points + 1};"
        t"tag={pgd.param('tag', str)};opt={none_val};n={42}"
    )
    q_mixed = pgd.compile(pgd.select(Guest).columns(mixed))
    assert "concat(" in q_mixed.sql

    empty_q = pgd.compile(pgd.select_expr(pgd.concat_template(t"")))
    assert empty_q.sql == "SELECT concat($1)"
    assert empty_q.params == ("",)

    sub_name = pgd.subquery(pgd.select(Guest).columns(Guest.first_name).limit(1))
    e_sub = pgd.concat_template(t"hi {sub_name}")
    assert pgd.compile(pgd.select_expr(e_sub), search_path="tenant_a").sql

    # like_template / ilike_template: static wildcards preserved; interpolated values escaped.
    prefix = "100%_vip"
    needle = r"a\b_c"
    q_like = pgd.compile(pgd.select(Guest).where(Guest.email.like_template(t"{prefix}%{needle}_")))
    assert "LIKE $1 ESCAPE $2" in q_like.sql
    assert q_like.params == (r"100\%\_vip%a\\b\_c_", "\\")

    q_ilike = pgd.compile(pgd.select(Guest).where(Guest.email.ilike_template(t"%{needle}%")))
    assert "ILIKE $1 ESCAPE $2" in q_ilike.sql
    assert q_ilike.params == (r"%a\\b\_c%", "\\")

    # Subquery carrier recompile on like_template.
    e_sub_like = sub_name.like_template(t"{prefix}%")
    assert pgd.compile(pgd.select_expr(e_sub_like), search_path="tenant_a").sql

    # Guardrails: reject bare str, format_spec/conversion, None, unsupported types, Settings.
    with pytest.raises(TypeError, match="PEP 750 t-string Template"):
        pgd.concat_template(cast(Any, "SELECT 1"))
    with pytest.raises(TypeError, match="PEP 750 t-string Template"):
        Guest.email.like_template(cast(Any, "%admin%"))
    with pytest.raises(ValueError, match="format specs"):
        pgd.concat_template(t"{Guest.first_name!r}")
    with pytest.raises(ValueError, match="format specs"):
        Guest.email.like_template(t"{prefix:>10}%")
    with pytest.raises(TypeError, match="SQL NULL / None"):
        Guest.email.like_template(t"{none_val}%")
    with pytest.raises(TypeError, match="interpolations must be str"):
        Guest.email.ilike_template(t"{123}%")
    with pytest.raises(TypeError, match="Col, Expr, ParamRef, or scalar"):
        pgd.concat_template(t"{ {'bad': 1} }")
    with pytest.raises(TypeError, match="Setting"):
        pgd.concat_template(t"{pgd.setting('app.x', str)}")

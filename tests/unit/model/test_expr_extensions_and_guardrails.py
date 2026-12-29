"""Unit tests for named func args, array subscripting, ctid, datetimes, RLS InitPlan, logical_fk."""

import importlib
from datetime import UTC, datetime, tzinfo
from typing import Annotated
from zoneinfo import ZoneInfo

import pytest
from pydantic import AwareDatetime, NaiveDatetime

import pgdorm as pgd
from pgdorm.model import resolve_pg_type
from tests.test_support.dorm import Guest, Region, Room

_codecs = importlib.import_module("pgdorm.runtime._primitives._pg_codecs")
_oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")

pytestmark = pytest.mark.unit


class _NullOffsetTz(tzinfo):
    def utcoffset(self, dt: datetime | None) -> None:
        return None

    def dst(self, dt: datetime | None) -> None:
        return None

    def tzname(self, dt: datetime | None) -> str:
        return "NULL"


def test_func_named_args_compile_ddl_and_validation() -> None:
    p_days = pgd.param("days", int)
    expr = pgd.func(
        "make_interval",
        named={"days": p_days, "secs": 30},
        returns=pgd.types.Interval,
    )
    q = pgd.compile(pgd.select_expr(expr))
    assert q.sql == "SELECT make_interval(days => $1, secs => $2)"
    assert q.param_names == ("days", "")

    # Attribute syntax + positional + named mixed + DDL rendering
    expr_attr = pgd.func.make_interval(1, named={"secs": 5})
    assert pgd.compile(pgd.select_expr(expr_attr)).sql == "SELECT make_interval($1, secs => $2)"
    assert expr_attr.to_ddl_sql() == "make_interval(1, secs => 5)"

    # AST children() and map_children() traverse named_args
    node = expr_attr.node
    assert len(node.children()) == 2
    mapped = node.map_children(lambda c: c)
    assert mapped == node

    # Validation
    with pytest.raises(TypeError, match="expects a Mapping"):
        pgd.func("make_interval", named=[("days", 1)])  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="Invalid PostgreSQL named function argument"):
        pgd.func("make_interval", named={"bad;sql": 1})
    with pytest.raises(ValueError, match="Invalid PostgreSQL named function argument"):
        pgd.func("make_interval", named={"": 1})


def test_array_subscripting_compile_ddl_and_validation() -> None:
    agg = pgd.fn.array_agg(Guest.peanut_points, order_by=Guest.peanut_points.desc()).filter(
        Guest.peanut_points > 0
    )
    first_get = agg.array_get(1)
    first_idx = agg[1]
    assert (
        pgd.compile(pgd.select(Guest).columns(first_get)).sql
        == pgd.compile(pgd.select(Guest).columns(first_idx)).sql
    )
    assert (
        "SELECT (array_agg(peanut_points ORDER BY peanut_points DESC) "
        "FILTER (WHERE peanut_points > $1))[$2]"
    ) in pgd.compile(pgd.select(Guest).columns(first_idx)).sql

    # Column subscripting (no extra outer parens) + slices + DDL emission
    tags_col = Room.amenities
    assert pgd.compile(pgd.select(Room).columns(tags_col[1])).sql.startswith("SELECT amenities[$1]")
    assert pgd.compile(pgd.select(Room).columns(tags_col[1:3])).sql.startswith(
        "SELECT amenities[$1:$2]"
    )
    assert pgd.compile(pgd.select(Room).columns(tags_col[:2])).sql.startswith(
        "SELECT amenities[:$1]"
    )
    assert pgd.compile(pgd.select(Room).columns(tags_col[2:])).sql.startswith(
        "SELECT amenities[$1:]"
    )
    assert pgd.compile(pgd.select(Room).columns(tags_col[:])).sql.startswith("SELECT amenities[:]")
    assert tags_col[1].to_ddl_sql() == "amenities[1]"
    assert tags_col[1:3].to_ddl_sql() == "amenities[1:3]"
    assert tags_col[:].to_ddl_sql() == "amenities[:]"
    assert (
        pgd.func("string_to_array", Guest.first_name, ",", returns=list[str])
        .array_get(1)
        .to_ddl_sql()
        == "(string_to_array(first_name, ','))[1]"
    )

    # AST traversal on slice node
    sl_node = tags_col[1:3].node
    assert len(sl_node.children()) == 3
    assert sl_node.map_children(lambda c: c) == sl_node
    open_node = tags_col[:].node
    assert len(open_node.children()) == 1
    assert open_node.map_children(lambda c: c) == open_node

    # Dynamic index param
    idx_param = pgd.param("i", int)
    c_dyn = pgd.compile(pgd.select(Room).columns(tags_col[idx_param]))
    assert c_dyn.param_names == ("i",)

    # Validation
    with pytest.raises(TypeError, match="requires an array expression"):
        Guest.first_name.array_get(1)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="requires an array expression"):
        Guest.first_name.array_slice(1, 2)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="got bool"):
        tags_col.array_get(True)
    with pytest.raises(TypeError, match="expects an int or integer Expr"):
        tags_col.array_get("1")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="step value"):
        _ = tags_col[1:3:2]


def test_ctid_system_column_helper() -> None:
    ct = pgd.ctid(Guest)
    assert ct.name == "ctid"
    assert ct.pg_type == "tid"
    assert ct.is_system is True

    sub = (
        pgd.select(Guest)
        .columns(pgd.ctid(Guest))
        .where(Guest.peanut_points == 0)
        .limit(100, allow_unordered=True, reason="batched ctid delete chunk")
    )
    del_q = pgd.compile(pgd.delete(Guest).where(pgd.in_subquery(pgd.ctid(Guest), sub)))
    assert "WHERE ctid IN (" in del_q.sql
    assert "SELECT guest.ctid" in del_q.sql

    g_alias = Guest.alias("g")
    assert "g.ctid" in pgd.compile(pgd.select(g_alias).columns(pgd.ctid(g_alias))).sql


def test_pydantic_aware_and_naive_datetime_resolution_and_codec_guard() -> None:
    assert resolve_pg_type(AwareDatetime).pg_type == "timestamptz"
    assert resolve_pg_type(NaiveDatetime).pg_type == "timestamp"
    assert resolve_pg_type(Annotated[AwareDatetime, "meta"]).pg_type == "timestamptz"

    aware = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    naive = datetime(2026, 5, 1, 12, 0)
    null_tz = datetime(2026, 5, 1, 12, 0, tzinfo=_NullOffsetTz())
    zi_dt = datetime(2026, 5, 1, 12, 0, tzinfo=ZoneInfo("UTC"))

    assert _codecs._norm_timestamptz(aware) == aware
    assert _codecs._norm_timestamptz(zi_dt) == zi_dt
    assert list(
        _codecs._norm_array_param([zi_dt], _oids.OID_TIMESTAMPTZ_ARRAY, _oids.OID_TIMESTAMPTZ).items
    ) == [zi_dt]
    assert list(
        _codecs._norm_array_param([aware], _oids.OID_TIMESTAMPTZ_ARRAY, _oids.OID_TIMESTAMPTZ).items
    ) == [aware]
    with pytest.raises(TypeError, match="timezone-aware"):
        _codecs._norm_timestamptz(naive)
    with pytest.raises(TypeError, match="timezone-aware"):
        _codecs._norm_timestamptz(null_tz)
    with pytest.raises(TypeError, match="timezone-aware"):
        _codecs._norm_array_param([null_tz], _oids.OID_TIMESTAMPTZ_ARRAY, _oids.OID_TIMESTAMPTZ)
    with pytest.raises(TypeError, match="timezone-aware"):
        _codecs._norm_array_param(
            [None, null_tz], _oids.OID_TIMESTAMPTZ_ARRAY, _oids.OID_TIMESTAMPTZ
        )


def test_rls_policy_wraps_setting_current_in_initplan() -> None:
    s_int = pgd.setting("app.tenant_id", int)
    s_txt = pgd.setting("app.region_code", str)

    p1 = pgd.Policy("tenant_iso", using=Guest.guest_id == s_int.current())
    assert p1.using_sql == (
        "guest_id = (SELECT cast(nullif(current_setting('app.tenant_id', TRUE), '') AS BIGINT))"
    )
    # Non-nullif / bare text Setting.current() also wrapped exactly once
    p2 = pgd.Policy(
        "region_iso",
        using=Region.code == s_txt.current(missing_ok=False, empty_as_null=False),
    )
    assert p2.using_sql == "code = (SELECT current_setting('app.region_code', FALSE))"
    p3 = pgd.Policy("region_nullif", using=Region.code == s_txt.current())
    assert p3.using_sql == "code = (SELECT nullif(current_setting('app.region_code', TRUE), ''))"

    # DDL (non-policy) and normal SELECT queries stay unwrapped
    assert s_int.current().to_ddl_sql() == (
        "cast(nullif(current_setting('app.tenant_id', TRUE), '') AS BIGINT)"
    )
    assert (
        "(SELECT "
        not in pgd.compile(pgd.select(Guest).where(Guest.guest_id == s_int.current())).sql
    )


@pytest.mark.negative_guardrail
def test_logical_fk_reason_opt_out_for_managed_tables() -> None:
    with pytest.raises(pgd.errors.SchemaLintError, match="reason="):

        class _NoReasonAudit(pgd.Table, schema="desk"):
            no_reason_audit_id: pgd.Col[int] = pgd.pk()
            guest_id: pgd.Col[int] = pgd.logical_fk(Guest.guest_id)

    with pytest.raises(pgd.errors.SchemaLintError, match="non-empty string"):

        class _BlankReasonAudit(pgd.Table, schema="desk"):
            blank_reason_audit_id: pgd.Col[int] = pgd.pk()
            guest_id: pgd.Col[int] = pgd.logical_fk(Guest.guest_id, reason="   ")

    # Explicit non-empty reason succeeds without emitting a physical FK constraint
    spec = pgd.logical_fk(
        Guest.guest_id, reason="append-only audit log outlives hard-deleted guests"
    )
    assert spec.is_logical_fk is True
    assert spec.fk_target is Guest.guest_id
    assert spec.fk_auto_index is True

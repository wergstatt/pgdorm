"""Unit tests for `PG19_IMAGE` and `assert_sql_cov(...)` diagnostics."""

import importlib
import inspect
from datetime import UTC, datetime
from enum import IntEnum
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

import pytest

import pgdorm as pgd
from pgdorm.migrate import CreateTable, compile_plan, snapshot_from_tables
from pgdorm.query import CycleClause
from pgdorm.query._internal import compile_statement, extract_coverage_cols
from pgdorm.testing import (
    PG18_IMAGE,
    PG19_IMAGE,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageReport,
    TestDB,
    assert_rls_coverage,
    assert_sql_cov,
    postgres_container,
)
from pgdorm.typing import Trace
from tests.test_support.dorm import Booking, Dormitory, Guest, Region, RoomAvailability, SpeciesType
from tests.test_support.sql_cov_helpers import make_branch, make_query

pytestmark = pytest.mark.unit

_B_TRUE = make_branch(0, outcome="true", sql_fragment="x > $1", description="predicate true")
_B_FALSE = make_branch(1, outcome="false", sql_fragment="x > $1", description="predicate false")


def test_pg19_image_constant_and_container_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert (PG18_IMAGE, PG19_IMAGE) == ("postgres:18-alpine", "postgres:19-alpine")
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    assert postgres_container(image=PG19_IMAGE).image == PG19_IMAGE


@pytest.mark.parametrize("invalid", [-0.1, 100.1, float("nan")])
def test_assert_sql_cov_validates_fail_under_bounds(invalid: float) -> None:
    with pytest.raises(ValueError, match="fail_under must be between"):
        assert_sql_cov(SqlCoverageReport(), fail_under=invalid)


def test_assert_sql_cov_empty_and_passing_reports() -> None:
    with pytest.raises(AssertionError, match="0 coverable branches"):
        assert_sql_cov(SqlCoverageReport(), fail_under=0.0)
    with pytest.raises(AssertionError, match="0 coverable branches"):
        assert_sql_cov(SqlCoverageReport())
    assert_sql_cov(
        SqlCoverageReport(
            queries=(make_query("abcd1234ef567890", branches=(_B_TRUE, _B_FALSE), hit_mask=0b11),)
        )
    )
    assert_sql_cov(
        SqlCoverageReport(
            queries=(make_query("abcd1234ef567890", branches=(_B_TRUE, _B_FALSE), hit_mask=0b01),)
        ),
        fail_under=50.0,
    )


def test_assert_sql_cov_reports_missed_branches_with_location_sql_and_labels() -> None:
    bt = make_branch(0, outcome="true", sql_fragment="floor > $1", description="predicate true")
    bf = make_branch(1, outcome="false", sql_fragment="floor > $1", description="predicate false")
    long_sql = "SELECT " + ", ".join(f"col_{i}" for i in range(40)) + " FROM room WHERE floor > $1"
    report = SqlCoverageReport(
        queries=(
            make_query(
                "1111222233334444",
                "SELECT room_id FROM room WHERE floor = $1",
                branches=(bt,),
                hit_mask=0b1,
            ),
            make_query(
                "aaaa1111bbbb2222",
                "SELECT room_id\nFROM room\nWHERE floor > $1",
                op_tag="rooms.upper",
                callsites=(
                    SqlCallsite(file=Path("app/rooms.py"), line=42, function="upper_rooms"),
                ),
                branches=(bt, bf),
                hit_mask=0b01,
            ),
            make_query("cccc3333dddd4444", long_sql, branches=(bt, bf)),
            make_query(
                "eeee5555ffff6666",
                "SELECT 1 FROM room WHERE floor > $1",
                op_tag="rooms.tagged",
                branches=(bt,),
            ),
            make_query(
                "9999888877776666",
                "SELECT room_id FROM room WHERE floor > $1",
                callsites=(SqlCallsite(file=Path("app/rooms.py"), line=99, function="plain_fn"),),
                branches=(bt,),
            ),
        )
    )
    with pytest.raises(AssertionError) as exc_info:
        assert_sql_cov(report, fail_under=100.0)
    msg = str(exc_info.value)
    assert "111122223333" not in msg
    for token in (
        "is below fail_under=100.0%",
        "app/rooms.py:42 (upper_rooms) [rooms.upper]",
        "app/rooms.py:99 (plain_fn)",
        "[rooms.tagged] (eeee5555)",
        "cccc3333dddd",
        "SQL: SELECT room_id FROM room WHERE floor > $1",
        "...",
        "MISS where_predicate:false [b1] — floor > $1 (predicate false)",
    ):
        assert token in msg


def test_assert_sql_cov_unprobeable_handling_and_combined_diagnostics() -> None:
    covered_q = make_query("aaaa000011112222", branches=(_B_TRUE,), hit_mask=0b1)
    unack = make_query(
        "bbbb000011112222",
        "SELECT custom_fn(room_id) FROM room",
        callsites=(SqlCallsite(file=Path("app/custom.py"), line=17, function="run_custom"),),
        unprobeable_reason="unknown function custom_fn",
    )
    ack = make_query(
        "cccc000011112222",
        "SELECT ext_fn(room_id) FROM room",
        callsites=(SqlCallsite(file=Path("app/custom.py"), line=25, function="run_ext"),),
        unprobeable_reason="extension function ext_fn",
        unprobeable_ack_reason="pg_trgm extension operator",
    )
    assert_sql_cov(SqlCoverageReport(queries=(covered_q, ack)))

    report_unack = SqlCoverageReport(queries=(covered_q, unack))
    with pytest.raises(AssertionError) as exc_info:
        assert_sql_cov(report_unack)
    for token in (
        "Unacknowledged unprobeable SQL queries (1):",
        "app/custom.py:17 (run_custom) — unknown function custom_fn",
        "SQL: SELECT custom_fn(room_id) FROM room",
        "allow_unprobeable",
    ):
        assert token in str(exc_info.value)
    assert_sql_cov(report_unack, allow_unprobeable=True)

    partial = make_query(
        "dddd000011112222",
        "SELECT room_id FROM room WHERE floor > $1",
        callsites=(SqlCallsite(file=Path("app/custom.py"), line=31, function="partial_fn"),),
        branches=(_B_TRUE, _B_FALSE),
        hit_mask=0b01,
    )
    with pytest.raises(AssertionError) as combined_exc:
        assert_sql_cov(SqlCoverageReport(queries=(partial, unack)))
    for token in (
        "Unacknowledged unprobeable SQL queries (1):",
        "is below fail_under=100.0%",
        "app/custom.py:31 (partial_fn)",
    ):
        assert token in str(combined_exc.value)


async def test_assert_rls_coverage_requires_role_and_testdb_defaults_non_owning() -> None:
    _flatten_reset_items = importlib.import_module("pgdorm.testing._fixtures")._flatten_reset_items
    with pytest.raises(TypeError, match=r"role must be a pg\.Role instance"):
        await assert_rls_coverage(object(), Guest, role="raw_role")  # ty: ignore[invalid-argument-type]
    reg = pgd.Registry(Region, SpeciesType)
    assert _flatten_reset_items((reg, Region)) == (Region, SpeciesType)
    assert _flatten_reset_items((reg.freeze(),)) == (Region, SpeciesType)
    assert inspect.signature(TestDB.__init__).parameters["owns_pool"].default is False


def test_implicit_fk_join_and_explicit_on_join_emit_identical_coverage_probes() -> None:
    rec_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
    q_imp = pgd.select(Booking).join(Guest).columns(Booking.booking_id, Guest.email)
    q_exp = (
        pgd.select(Booking)
        .join(Guest, on=Booking.primary_guest_id == Guest.guest_id)
        .columns(Booking.booking_id, Guest.email)
    )
    c_imp, c_exp = compile_statement(q_imp), compile_statement(q_exp)
    assert (c_imp.sql, c_imp.shape_hash) == (c_exp.sql, c_exp.shape_hash)

    nn_imp, rc_imp = extract_coverage_cols(q_imp)
    nn_exp, rc_exp = extract_coverage_cols(q_exp)
    p_imp = c_imp.inspect_coverage(
        rec_mod.CoverageSchemaSpec(not_null_cols=nn_imp, range_cols=rc_imp)
    )
    p_exp = c_exp.inspect_coverage(
        rec_mod.CoverageSchemaSpec(not_null_cols=nn_exp, range_cols=rc_exp)
    )
    assert p_imp.probe_sql == p_exp.probe_sql
    imp_br = [(b.kind, b.outcome, b.sql_fragment) for b in p_imp.branches]
    assert imp_br == [(b.kind, b.outcome, b.sql_fragment) for b in p_exp.branches]
    assert any(kind == SqlBranchKind.JOIN_PREDICATE.value for kind, _, _ in imp_br)


def test_recursive_cte_non_null_propagation_prunes_unreachable_unknown_probes() -> None:
    rec_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
    depth_zero = pgd.lit(0).alias("depth")
    tree = pgd.recursive_cte(
        "region_tree",
        base=pgd.select(Region).columns(Region.region_id, depth_zero).where(Region.code == "R0"),
        step=lambda ref: (
            pgd.select(ref)
            .join(Region, on=Region.parent_region_id == ref[Region.region_id])
            .columns(Region.region_id, (ref[depth_zero] + 1).alias("depth"))
            .where(ref[depth_zero] < 5)
        ),
        columns=("region_id", "depth"),
        cycle=CycleClause(columns=("region_id",), set_col="is_cycle", using_col="path"),
    )
    query = pgd.with_(
        tree,
        query=pgd.select(tree)
        .columns(tree[Region.region_id], tree[depth_zero], tree.cycle_flag)
        .where((tree[depth_zero] >= 0) & (~tree.cycle_flag)),
    )
    nn, rc = extract_coverage_cols(query)
    prepared = compile_statement(query).inspect_coverage(
        rec_mod.CoverageSchemaSpec(not_null_cols=nn, range_cols=rc)
    )
    assert [
        b
        for b in prepared.branches
        if b.kind == SqlBranchKind.WHERE_PREDICATE.value and b.outcome == "unknown"
    ] == []
    assert any(
        b.kind == SqlBranchKind.JOIN_PREDICATE.value and b.outcome == "unknown"
        for b in prepared.branches
    )


def test_unlogged_create_table_ddl_and_wire_pgdorm_error_hierarchy() -> None:
    unlogged_snap = snapshot_from_tables(RoomAvailability, schema="ops").tables["room_availability"]
    logged_snap = snapshot_from_tables(Dormitory, schema="core").tables["dormitory"]
    assert (unlogged_snap.unlogged, logged_snap.unlogged) == (True, False)
    unlogged_sql = compile_plan([CreateTable(table=unlogged_snap)], schema="ops").steps[0].sql
    logged_sql = compile_plan([CreateTable(table=logged_snap)], schema="core").steps[0].sql
    assert unlogged_sql is not None
    assert unlogged_sql.startswith("CREATE UNLOGGED TABLE IF NOT EXISTS ops.room_availability")
    assert logged_sql is not None
    assert logged_sql.startswith("CREATE TABLE IF NOT EXISTS core.dormitory")

    assert issubclass(pgd.errors.PgdormError, Exception)
    for exc_cls in (
        pgd.errors.PostgresError,
        pgd.errors.SubtransactionLimitError,
        pgd.errors.TooManyRequestsError,
        pgd.errors.UniqueViolationError,
        pgd.errors.CheckViolationError,
    ):
        assert issubclass(exc_cls, pgd.errors.PgdormError)
        assert issubclass(exc_cls, RuntimeError)


def test_serialize_value_singledispatch_mro_and_trace_flushes() -> None:
    assert_m = importlib.import_module("pgdorm.testing._assertions")
    trace_m = importlib.import_module("pgdorm.runtime._primitives._trace")

    class _Color(IntEnum):
        RED = 1

    class _Pair(NamedTuple):
        k: int
        v: str

    trace = Trace()
    trace._events.append(
        trace_m.WireFlushInfo(
            sync_count=1, statements=(trace_m.ExecutedStmtInfo(sql="SELECT 1\nFROM core.region"),)
        )
    )
    assert assert_m._serialize_value(datetime(2026, 1, 1, tzinfo=UTC)) == "<datetime(UTC)>"
    assert assert_m._serialize_value(uuid4()) == "<UUID(v4)>"
    assert assert_m._serialize_value(_Color.RED) == "_Color.RED"
    assert assert_m._serialize_value(pgd.types.Range(1, 5)) == "Range([1, 5))"
    assert "Wave(sync=1" in assert_m._serialize_value(trace)
    assert "Region(" in assert_m._serialize_value(Region(code="EU", name="Europe"))
    assert assert_m._serialize_value(_Pair(1, "x")) == "(1, 'x')"
    assert assert_m._serialize_value([1, 2]) == "[1, 2]"
    assert assert_m._serialize_value(42) == "42"

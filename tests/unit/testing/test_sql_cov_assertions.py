"""Unit tests for `PG19_IMAGE` and `assert_sql_cov(...)` diagnostics."""

import pytest

from pgdorm.testing import (
    PG18_IMAGE,
    PG19_IMAGE,
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageReport,
    SqlQueryCoverage,
    assert_sql_cov,
    postgres_container,
)

pytestmark = pytest.mark.unit


def _make_branch(branch_id: str, outcome: str, *, fragment: str = "x > $1") -> SqlBranch:
    return SqlBranch(
        branch_id=branch_id,
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome=outcome,
        sql_fragment=fragment,
        description=f"predicate {outcome}",
    )


def _make_query(
    *,
    shape_hash: str = "abcd1234ef567890",
    sql: str = "SELECT room_id\nFROM room\nWHERE floor > $1",
    op_tag: str | None = None,
    callsites: tuple[SqlCallsite, ...] = (),
    branches: tuple[SqlBranch, ...] = (),
    hit_mask: int = 0,
    unprobeable_reason: str | None = None,
    unprobeable_ack_reason: str | None = None,
) -> SqlQueryCoverage:
    hit_counts = tuple(1 if ((hit_mask >> i) & 1) else 0 for i in range(len(branches)))
    return SqlQueryCoverage(
        shape_hash=shape_hash,
        sql=sql,
        op_tag=op_tag,
        callsites=callsites,
        branches=branches,
        hit_mask=hit_mask,
        hit_counts=hit_counts,
        executions=1,
        unprobeable_reason=unprobeable_reason,
        unprobeable_ack_reason=unprobeable_ack_reason,
    )


def test_pg19_image_constant_and_container_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert PG18_IMAGE == "postgres:18-alpine"
    assert PG19_IMAGE == "postgres:19-alpine"
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    ctr = postgres_container(image=PG19_IMAGE)
    assert ctr.image == PG19_IMAGE


def test_assert_sql_cov_validates_fail_under_bounds() -> None:
    empty = SqlCoverageReport()
    for invalid in (-0.1, 100.1, float("nan")):
        with pytest.raises(ValueError, match="fail_under must be between"):
            assert_sql_cov(empty, fail_under=invalid)


def test_assert_sql_cov_empty_and_passing_reports() -> None:
    empty = SqlCoverageReport()
    assert_sql_cov(empty, fail_under=0.0)
    with pytest.raises(AssertionError, match="0 coverable branches"):
        assert_sql_cov(empty)

    b_true = _make_branch("b0", "true")
    b_false = _make_branch("b1", "false")
    covered_q = _make_query(branches=(b_true, b_false), hit_mask=0b11)
    assert_sql_cov(SqlCoverageReport(queries=(covered_q,)))

    # Partial coverage passes when fail_under is met.
    half_q = _make_query(branches=(b_true, b_false), hit_mask=0b01)
    assert_sql_cov(SqlCoverageReport(queries=(half_q,)), fail_under=50.0)


def test_assert_sql_cov_reports_missed_branches_with_location_sql_and_labels() -> None:
    b_true = _make_branch("b0", "true", fragment="floor > $1")
    b_false = _make_branch("b1", "false", fragment="floor > $1")
    long_sql = "SELECT " + ", ".join(f"col_{i}" for i in range(40)) + " FROM room WHERE floor > $1"

    fully_covered = _make_query(
        shape_hash="1111222233334444",
        sql="SELECT room_id FROM room WHERE floor = $1",
        branches=(b_true,),
        hit_mask=0b1,
    )
    partial_with_callsite = _make_query(
        shape_hash="aaaa1111bbbb2222",
        sql="SELECT room_id\nFROM room\nWHERE floor > $1",
        op_tag="rooms.upper",
        callsites=(SqlCallsite(file="app/rooms.py", line=42, function="upper_rooms"),),
        branches=(b_true, b_false),
        hit_mask=0b01,
    )
    partial_no_callsite_long = _make_query(
        shape_hash="cccc3333dddd4444",
        sql=long_sql,
        branches=(b_true, b_false),
        hit_mask=0b00,
    )
    partial_tag_no_callsite = _make_query(
        shape_hash="eeee5555ffff6666",
        sql="SELECT 1 FROM room WHERE floor > $1",
        op_tag="rooms.tagged",
        branches=(b_true,),
        hit_mask=0b0,
    )
    partial_callsite_no_tag = _make_query(
        shape_hash="9999888877776666",
        sql="SELECT room_id FROM room WHERE floor > $1",
        callsites=(SqlCallsite(file="app/rooms.py", line=99, function="plain_fn"),),
        branches=(b_true,),
        hit_mask=0b0,
    )

    report = SqlCoverageReport(
        queries=(
            fully_covered,
            partial_with_callsite,
            partial_no_callsite_long,
            partial_tag_no_callsite,
            partial_callsite_no_tag,
        )
    )
    with pytest.raises(AssertionError) as exc_info:
        assert_sql_cov(report, fail_under=100.0)

    msg = str(exc_info.value)
    assert "is below fail_under=100.0%" in msg
    assert "111122223333" not in msg  # fully covered query omitted
    assert "app/rooms.py:42 (upper_rooms) [rooms.upper]" in msg
    assert "app/rooms.py:99 (plain_fn)" in msg
    assert "[rooms.tagged] (eeee5555)" in msg
    assert "cccc3333dddd" in msg
    assert "SQL: SELECT room_id FROM room WHERE floor > $1" in msg
    assert "..." in msg  # long SQL snippet truncated
    assert "MISS where_predicate:false [b1] — floor > $1 (predicate false)" in msg


def test_assert_sql_cov_unprobeable_handling_and_combined_diagnostics() -> None:
    b_true = _make_branch("b0", "true")
    b_false = _make_branch("b1", "false")
    covered_q = _make_query(shape_hash="aaaa000011112222", branches=(b_true,), hit_mask=0b1)
    unack_unprobeable = _make_query(
        shape_hash="bbbb000011112222",
        sql="SELECT custom_fn(room_id) FROM room",
        callsites=(SqlCallsite(file="app/custom.py", line=17, function="run_custom"),),
        unprobeable_reason="unknown function custom_fn",
    )
    ack_unprobeable = _make_query(
        shape_hash="cccc000011112222",
        sql="SELECT ext_fn(room_id) FROM room",
        callsites=(SqlCallsite(file="app/custom.py", line=25, function="run_ext"),),
        unprobeable_reason="extension function ext_fn",
        unprobeable_ack_reason="pg_trgm extension operator",
    )

    # Acknowledged unprobeable passes even with allow_unprobeable=False.
    assert_sql_cov(SqlCoverageReport(queries=(covered_q, ack_unprobeable)))

    # Unacknowledged unprobeable fails by default with file:line, SQL snippet, and reason.
    report_unack = SqlCoverageReport(queries=(covered_q, unack_unprobeable))
    with pytest.raises(AssertionError) as exc_info:
        assert_sql_cov(report_unack)
    msg = str(exc_info.value)
    assert "Unacknowledged unprobeable SQL queries (1):" in msg
    assert "app/custom.py:17 (run_custom) — unknown function custom_fn" in msg
    assert "SQL: SELECT custom_fn(room_id) FROM room" in msg
    assert "allow_unprobeable" in msg

    # Opt-in allow_unprobeable=True accepts unacknowledged unprobeable queries.
    assert_sql_cov(report_unack, allow_unprobeable=True)

    # Both unprobeable AND missed branches are reported together in one AssertionError.
    partial_q = _make_query(
        shape_hash="dddd000011112222",
        sql="SELECT room_id FROM room WHERE floor > $1",
        callsites=(SqlCallsite(file="app/custom.py", line=31, function="partial_fn"),),
        branches=(b_true, b_false),
        hit_mask=0b01,
    )
    combined = SqlCoverageReport(queries=(partial_q, unack_unprobeable))
    with pytest.raises(AssertionError) as combined_exc:
        assert_sql_cov(combined)
    combined_msg = str(combined_exc.value)
    assert "Unacknowledged unprobeable SQL queries (1):" in combined_msg
    assert "is below fail_under=100.0%" in combined_msg
    assert "app/custom.py:31 (partial_fn)" in combined_msg


async def test_assert_rls_coverage_requires_role_and_testdb_defaults_non_owning() -> None:
    import importlib

    import pgdorm as pgd
    from pgdorm.testing import TestDB, assert_rls_coverage
    from tests.test_support.dorm import Guest, Region, SpeciesType

    _flatten_reset_items = importlib.import_module("pgdorm.testing._fixtures")._flatten_reset_items

    with pytest.raises(TypeError, match=r"role must be a pg\.Role instance"):
        await assert_rls_coverage(
            object(),  # ty: ignore[invalid-argument-type]
            Guest,
            role="raw_role",  # ty: ignore[invalid-argument-type]
        )

    reg = pgd.Registry(Region, SpeciesType)
    assert _flatten_reset_items((reg, Region)) == (Region, SpeciesType)
    assert _flatten_reset_items((reg.freeze(),)) == (Region, SpeciesType)

    import inspect

    sig = inspect.signature(TestDB.__init__)
    assert sig.parameters["owns_pool"].default is False


def test_implicit_fk_join_and_explicit_on_join_emit_identical_coverage_probes() -> None:
    import importlib

    import pgdorm as pgd
    from pgdorm.query._internal import compile_statement, extract_coverage_meta
    from tests.test_support.dorm import Booking, Guest

    rec_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")

    q_implicit = pgd.select(Booking).join(Guest).columns(Booking.booking_id, Guest.email)
    q_explicit = (
        pgd.select(Booking)
        .join(Guest, on=Booking.primary_guest_id == Guest.guest_id)
        .columns(Booking.booking_id, Guest.email)
    )

    c_implicit = compile_statement(q_implicit)
    c_explicit = compile_statement(q_explicit)
    assert c_implicit.sql == c_explicit.sql
    assert c_implicit.shape_hash == c_explicit.shape_hash

    nn_imp, rc_imp, _ = extract_coverage_meta(q_implicit)
    nn_exp, rc_exp, _ = extract_coverage_meta(q_explicit)
    p_implicit = c_implicit.inspect_coverage(
        rec_mod.CoverageSchemaSpec(not_null_cols=nn_imp, range_cols=rc_imp)
    )
    p_explicit = c_explicit.inspect_coverage(
        rec_mod.CoverageSchemaSpec(not_null_cols=nn_exp, range_cols=rc_exp)
    )
    assert p_implicit.probe_sql == p_explicit.probe_sql
    imp_branches = [(b.kind, b.outcome, b.sql_fragment) for b in p_implicit.branches]
    exp_branches = [(b.kind, b.outcome, b.sql_fragment) for b in p_explicit.branches]
    assert imp_branches == exp_branches
    assert any(kind == SqlBranchKind.JOIN_PREDICATE.value for kind, _, _ in imp_branches)


def test_recursive_cte_non_null_propagation_prunes_unreachable_unknown_probes() -> None:
    import importlib

    import pgdorm as pgd
    from pgdorm.query import CycleClause
    from pgdorm.query._internal import compile_statement, extract_coverage_meta
    from tests.test_support.dorm import Region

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

    compiled = compile_statement(query)
    not_null, range_cols, _ = extract_coverage_meta(query)
    prepared = compiled.inspect_coverage(
        rec_mod.CoverageSchemaSpec(not_null_cols=not_null, range_cols=range_cols)
    )
    where_unknowns = [
        b
        for b in prepared.branches
        if b.kind == SqlBranchKind.WHERE_PREDICATE.value and b.outcome == "unknown"
    ]
    assert where_unknowns == [], f"unexpected unreachable unknown probes: {where_unknowns}"
    # Nullable Region.parent_region_id join predicate still preserves its unknown branch.
    assert any(
        b.kind == SqlBranchKind.JOIN_PREDICATE.value and b.outcome == "unknown"
        for b in prepared.branches
    )


def test_unlogged_create_table_ddl_and_wire_pgdorm_error_hierarchy() -> None:
    import pgdorm as pgd
    from pgdorm.migrate import CreateTable, compile_plan, snapshot_from_tables
    from tests.test_support.dorm import Dormitory, RoomAvailability

    unlogged_snap = snapshot_from_tables(RoomAvailability, schema="ops").tables["room_availability"]
    logged_snap = snapshot_from_tables(Dormitory, schema="core").tables["dormitory"]
    assert unlogged_snap.unlogged is True
    assert logged_snap.unlogged is False

    unlogged_plan = compile_plan([CreateTable(table=unlogged_snap)], schema="ops")
    unlogged_sql = unlogged_plan.steps[0].sql
    assert unlogged_sql is not None
    assert unlogged_sql.startswith("CREATE UNLOGGED TABLE IF NOT EXISTS ops.room_availability")
    logged_plan = compile_plan([CreateTable(table=logged_snap)], schema="core")
    logged_sql = logged_plan.steps[0].sql
    assert logged_sql is not None
    assert logged_sql.startswith("CREATE TABLE IF NOT EXISTS core.dormitory")

    assert issubclass(pgd.PgdormError, Exception)
    for exc_cls in (
        pgd.PostgresError,
        pgd.SubtransactionLimitError,
        pgd.TooManyRequestsError,
        pgd.UniqueViolationError,
        pgd.CheckViolationError,
    ):
        assert issubclass(exc_cls, pgd.PgdormError)
        assert issubclass(exc_cls, RuntimeError)


def test_serialize_value_singledispatch_mro_and_trace_flushes() -> None:
    import importlib
    from datetime import UTC, datetime
    from enum import IntEnum
    from typing import NamedTuple
    from uuid import uuid4

    import pgdorm as pgd
    from pgdorm.typing import Trace
    from tests.test_support.dorm import Region

    assert_m = importlib.import_module("pgdorm.testing._assertions")
    trace_m = importlib.import_module("pgdorm.runtime._primitives._trace")

    class _Color(IntEnum):
        RED = 1

    class _Pair(NamedTuple):
        k: int
        v: str

    stmt_info = trace_m.ExecutedStmtInfo(sql="SELECT 1\nFROM core.region")
    flush_info = trace_m.WireFlushInfo(sync_count=1, statements=(stmt_info,))
    trace = Trace()
    trace._events.append(flush_info)

    assert assert_m._serialize_value(datetime(2026, 1, 1, tzinfo=UTC)) == "<datetime(UTC)>"
    assert assert_m._serialize_value(uuid4()) == "<UUID(v4)>"
    assert assert_m._serialize_value(_Color.RED) == "_Color.RED"
    assert assert_m._serialize_value(pgd.Range(1, 5)) == "Range([1, 5))"
    assert "Wave(sync=1" in assert_m._serialize_value(trace)
    assert "Region(" in assert_m._serialize_value(Region(code="EU", name="Europe"))
    assert assert_m._serialize_value(_Pair(1, "x")) == "(1, 'x')"
    assert assert_m._serialize_value([1, 2]) == "[1, 2]"
    assert assert_m._serialize_value(42) == "42"

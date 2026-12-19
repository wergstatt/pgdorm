import importlib
from pathlib import Path

import pytest

import pgdorm as pg
from pgdorm.enums import SqlBranchKind
from pgdorm.query import (
    extract_coverage_cols,
    extract_not_null_cols,
    lateral,
    prepare,
    registered_prepared_queries,
    table_not_null_cols,
    table_range_cols,
)
from pgdorm.runtime import (
    SqlBranch,
    SqlCallsite,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
)
from pgdorm.testing import assert_sql_cov, discover_queries, sql_coverage
from pgdorm.typing import (
    SqlBranch as TypingSqlBranch,
)
from pgdorm.typing import (
    SqlBranchKind as TypingSqlBranchKind,
)
from pgdorm.typing import (
    SqlCallsite as TypingSqlCallsite,
)
from pgdorm.typing import (
    SqlCoverageRecorder as TypingSqlCoverageRecorder,
)
from pgdorm.typing import (
    SqlCoverageReport as TypingSqlCoverageReport,
)
from pgdorm.typing import (
    SqlQueryCoverage as TypingSqlQueryCoverage,
)
from tests.test_support.dorm import (
    Booking,
    DoorEvent,
    Dormitory,
    Guest,
    MudBath,
    Region,
    Room,
    Species,
    StageGuestFeed,
    Task,
)

pytestmark = pytest.mark.unit


def _make_branch(
    idx: int,
    *,
    kind: SqlBranchKind = SqlBranchKind.WHERE_PREDICATE,
    outcome: str = "true",
    decision_id: int = 0,
) -> SqlBranch:
    return SqlBranch(
        branch_id=f"b{idx}",
        kind=kind,
        outcome=outcome,
        sql_fragment=f"col_{idx} > 0",
        description=f"branch {idx} ({outcome})",
        decision_id=decision_id,
    )


def test_sql_branch_kind_and_typing_exports() -> None:
    expected = {
        "where_clause",
        "where_predicate",
        "having_clause",
        "having_predicate",
        "agg_filter_clause",
        "agg_filter_predicate",
        "case_arm",
        "case_predicate",
        "coalesce_arg",
        "nullif_outcome",
        "join_match",
        "join_predicate",
        "set_op_branch",
        "recursive_cte",
        "dml_match",
        "on_conflict_outcome",
        "merge_arm",
        "include_children",
        "seek_cursor",
        "optimistic_lock",
        "greatest_least_arg",
        "limit_offset",
        "distinct_outcome",
        "array_pred_outcome",
    }
    assert {m.value for m in SqlBranchKind} == expected
    assert len(SqlBranchKind) == 24
    assert TypingSqlBranchKind is SqlBranchKind
    assert TypingSqlCallsite is SqlCallsite
    assert TypingSqlBranch is SqlBranch
    assert TypingSqlQueryCoverage is SqlQueryCoverage
    assert TypingSqlCoverageReport is SqlCoverageReport
    assert TypingSqlCoverageRecorder is SqlCoverageRecorder


def test_sql_query_coverage_metrics_and_large_bitmask() -> None:
    branches = tuple(_make_branch(i) for i in range(80))
    mask = (1 << 0) | (1 << 63) | (1 << 64) | (1 << 79)
    q = SqlQueryCoverage(
        shape_hash="0123456789abcdef",
        sql="SELECT * FROM core.room WHERE ...",
        branches=branches,
        hit_mask=mask,
        hit_counts=tuple(1 if (mask >> i) & 1 else 0 for i in range(80)),
        executions=4,
    )
    assert q.total_count == 80
    assert q.covered_count == 4
    assert len(q.covered_branches) == 4
    assert len(q.missed_branches) == 76
    assert q.coverage_pct == pytest.approx(5.0)

    branchless = SqlQueryCoverage(shape_hash="aaaaaaaaaaaaaaaa", sql="SELECT * FROM core.room")
    assert branchless.total_count == 0
    assert branchless.covered_count == 0
    assert branchless.covered_branches == ()
    assert branchless.missed_branches == ()
    assert branchless.coverage_pct == 100.0

    unprobeable = SqlQueryCoverage(
        shape_hash="bbbbbbbbbbbbbbbb",
        sql="WITH w AS (DELETE FROM core.room RETURNING room_id) SELECT * FROM w",
        branches=branches[:2],
        hit_mask=0b11,
        unprobeable_reason="writable_cte",
    )
    assert unprobeable.total_count == 0
    assert unprobeable.covered_count == 0
    assert unprobeable.covered_branches == ()
    assert unprobeable.missed_branches == ()
    assert unprobeable.coverage_pct == 100.0


def test_report_merge_term_json_and_assertions(tmp_path: Path) -> None:
    b0 = _make_branch(0, outcome="true")
    b1 = _make_branch(1, outcome="false")
    cs_rel = SqlCallsite(
        file=str((Path.cwd() / "tests" / "sample_app.py").resolve()),
        line=42,
        function="list_rooms",
    )
    cs_abs = SqlCallsite(file="/external/app/orders.py", line=10, function="load_orders")

    q_part1 = SqlQueryCoverage(
        shape_hash="1111111111111111",
        sql="SELECT * FROM core.room WHERE capacity > $1",
        op_tag="rooms.list",
        callsites=(cs_rel,),
        branches=(b0, b1),
        hit_mask=0b01,
        hit_counts=(2, 0),
        executions=2,
    )
    q_part2 = SqlQueryCoverage(
        shape_hash="1111111111111111",
        sql="SELECT * FROM core.room WHERE capacity > $1",
        callsites=(cs_abs,),
        branches=(b0, b1),
        hit_mask=0b10,
        hit_counts=(0, 3),
        executions=3,
        probe_errors=("probe timeout",),
    )
    q_branchless = SqlQueryCoverage(
        shape_hash="2222222222222222",
        sql="SELECT * FROM core.room",
        executions=1,
    )
    q_unprobeable = SqlQueryCoverage(
        shape_hash="3333333333333333",
        sql="SELECT random()",
        op_tag="misc.rand",
        executions=1,
        unprobeable_reason="volatile_function:random",
    )
    q_no_cs = SqlQueryCoverage(
        shape_hash="4444444444444444",
        sql="SELECT * FROM core.guest WHERE active",
        branches=(b0, b1),
        hit_mask=0b01,
        hit_counts=(1, 0),
        executions=1,
    )
    q_ext_cs = SqlQueryCoverage(
        shape_hash="5555555555555555",
        sql="SELECT * FROM core.guest WHERE email IS NOT NULL",
        callsites=(cs_abs,),
        branches=(b0,),
        hit_mask=0b1,
        hit_counts=(1,),
        executions=1,
    )

    r1 = SqlCoverageReport(queries=(q_part1, q_branchless, q_no_cs))
    r2 = SqlCoverageReport(queries=(q_part2, q_branchless, q_unprobeable, q_ext_cs))

    assert r1.total_branches == 4
    assert r1.covered_branches == 2
    assert r1.missed_branches == 2
    assert r1.coverage_pct == pytest.approx(50.0)
    with pytest.raises(AssertionError, match=r"50\.0%"):
        r1.assert_min_coverage(75.0)
    with pytest.raises(ValueError, match=r"between 0\.0 and 100\.0"):
        r1.assert_min_coverage(101.0)
    with pytest.raises(ValueError, match=r"between 0\.0 and 100\.0"):
        r1.assert_min_coverage(float("nan"))
    with pytest.raises(AssertionError, match="0/0 coverable branches"):
        SqlCoverageReport().assert_min_coverage(1.0)
    SqlCoverageReport().assert_min_coverage(0.0)

    merged = r1.merge(r2)
    assert merged.total_branches == 5
    assert merged.covered_branches == 4
    assert merged.missed_branches == 1
    assert merged.coverage_pct == pytest.approx(80.0)
    assert len(merged.unprobeable_queries) == 1
    assert len(merged.probe_error_queries) == 1
    with pytest.raises(AssertionError, match="probe errors"):
        merged.assert_min_coverage(80.0)
    with pytest.raises(AssertionError, match="unacknowledged unprobeable"):
        merged.assert_min_coverage(80.0, allow_probe_errors=True)
    merged.assert_min_coverage(80.0, allow_unprobeable=True, allow_probe_errors=True)

    term_missing = merged.format_term(show_missing=True)
    assert "pgdorm SQL Branch Coverage" in term_missing
    assert "MISS where_predicate:false" in term_missing
    assert "Unprobeable queries (1):" in term_missing
    assert "volatile_function:random" in term_missing
    assert "Probe errors (1):" in term_missing
    assert "probe timeout" in term_missing
    assert "1 branchless, 1 unprobeable [1 unacknowledged], 1 probe errors" in term_missing

    term_compact = merged.format_term(show_missing=False)
    assert "MISS " not in term_compact

    # Payload + JSON + multi-file roundtrip
    f1 = tmp_path / "cov1.json"
    f2 = tmp_path / "cov2.json"
    f1.write_text(r1.to_json(), encoding="utf-8")
    f2.write_text(r2.to_json(), encoding="utf-8")
    roundtrip = SqlCoverageReport.merge_json_files((f1, f2))
    assert roundtrip == merged
    assert SqlCoverageReport.from_payload(merged.to_payload()) == merged
    assert SqlCoverageReport.merge_json_files(()) == SqlCoverageReport()


def test_report_payload_validation_errors(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="Expected JSON object"):
        SqlCoverageReport.from_json("[]")
    with pytest.raises(ValueError, match="Missing required 'schema_version'"):
        SqlCoverageReport.from_payload({})
    with pytest.raises(ValueError, match="Missing required 'schema_version'"):
        SqlCoverageReport.from_payload({"queries": []})
    with pytest.raises(TypeError, match="Expected list for 'queries'"):
        SqlCoverageReport.from_payload({"schema_version": 1, "queries": "bad"})
    with pytest.raises(TypeError, match="Expected object inside 'queries'"):
        SqlCoverageReport.from_payload({"schema_version": 1, "queries": [123]})
    with pytest.raises(TypeError, match="Expected string for 'hit_mask_hex'"):
        SqlCoverageReport.from_payload({"schema_version": 1, "queries": [{"hit_mask_hex": 1}]})
    with pytest.raises(TypeError, match=r"Expected str \| None for 'op_tag'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "op_tag": 42,
                        "hit_mask_hex": "0",
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match="Expected int for 'executions'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "op_tag": None,
                        "hit_mask_hex": "0",
                        "executions": True,
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match=r"Expected list\[int\] for 'hit_counts'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "hit_counts": "bad",
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match="Expected int inside 'hit_counts'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "hit_counts": [False],
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match=r"Expected list\[str\] for 'probe_errors'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "probe_errors": 9,
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match="Expected str inside 'probe_errors'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "probe_errors": [9],
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(ValueError, match="Missing required 'queries'"):
        SqlCoverageReport.from_payload({"schema_version": 1})
    with pytest.raises(ValueError, match="schema_version"):
        SqlCoverageReport.from_payload({"schema_version": 99, "queries": []})
    with pytest.raises(ValueError, match="schema_version"):
        SqlCoverageReport.from_payload({"schema_version": True, "queries": []})
    with pytest.raises(TypeError, match="Expected int for 'decision_id'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "executions": 1,
                        "branches": [
                            {
                                "branch_id": "b0",
                                "kind": "where_predicate",
                                "outcome": "true",
                                "sql_fragment": "x",
                                "description": "x",
                                "decision_id": True,
                            }
                        ],
                    }
                ],
            }
        )
    with pytest.raises(ValueError, match="decision_id must be non-negative"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "executions": 1,
                        "branches": [
                            {
                                "branch_id": "b0",
                                "kind": "where_predicate",
                                "outcome": "true",
                                "sql_fragment": "x",
                                "description": "x",
                                "decision_id": -1,
                            }
                        ],
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match="Expected bool for 'is_definition'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "executions": 1,
                        "callsites": [
                            {
                                "file": "a.py",
                                "line": 1,
                                "function": "f",
                                "is_definition": "yes",
                            }
                        ],
                    }
                ],
            }
        )
    bad_shard = tmp_path / "corrupt.json"
    bad_shard.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError, match=r"corrupt\.json"):
        SqlCoverageReport.merge_json_files((bad_shard,))
    missing_shard = tmp_path / "does_not_exist.json"
    with pytest.raises(ValueError, match=r"does_not_exist\.json"):
        SqlCoverageReport.merge_json_files((missing_shard,))
    with pytest.raises(ValueError, match="hit_mask_hex"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {"shape_hash": "a", "sql": "SELECT 1", "hit_mask_hex": "-1", "executions": 1}
                ],
            }
        )
    with pytest.raises(ValueError, match="hit_counts length"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "hit_counts": [1],
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(ValueError, match="hit_counts entries"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "branches": [
                            {
                                "branch_id": "b0",
                                "kind": "where_predicate",
                                "outcome": "true",
                                "sql_fragment": "x",
                                "description": "x",
                            }
                        ],
                        "hit_counts": [-1],
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(ValueError, match="executions must be non-negative"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {"shape_hash": "a", "sql": "SELECT 1", "hit_mask_hex": "0", "executions": -1}
                ],
            }
        )
    q_one = SqlQueryCoverage(
        shape_hash="dup",
        sql="SELECT 1",
        branches=(_make_branch(0),),
        hit_mask=1,
        hit_counts=(1,),
        executions=1,
    )
    q_two = SqlQueryCoverage(
        shape_hash="dup",
        sql="SELECT 1",
        branches=(_make_branch(0), _make_branch(1)),
        hit_mask=0,
        hit_counts=(0, 0),
        executions=1,
    )
    q_unp = SqlQueryCoverage(
        shape_hash="dup",
        sql="SELECT 1",
        executions=1,
        unprobeable_reason="no_ast",
    )
    with pytest.raises(ValueError, match="incompatible branches"):
        SqlCoverageReport(queries=(q_one,)).merge(SqlCoverageReport(queries=(q_two,)))
    with pytest.raises(ValueError, match="probeable and unprobeable"):
        SqlCoverageReport(queries=(q_one,)).merge(SqlCoverageReport(queries=(q_unp,)))


def test_recorder_lifecycle_and_sources_filtering(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="not a bare str"):
        SqlCoverageRecorder(sources="pgdorm")
    with pytest.raises(ValueError, match="non-empty"):
        SqlCoverageRecorder(sources=("   ",))

    app_dir = tmp_path / "myapp"
    app_dir.mkdir()
    app_file = (app_dir / "orders.py").resolve()
    app_file.write_text("# app\n", encoding="utf-8")
    test_file = (tmp_path / "tests" / "test_orders.py").resolve()

    pgdorm_migrate_file = str(
        (Path(pg.__file__).resolve().parent / "migrate" / "_catalog" / "_from_pg.py").resolve()
    )
    pgdorm_doctor_file = str(
        (Path(pg.__file__).resolve().parent / "runtime" / "_doctor.py").resolve()
    )

    cs_app = SqlCallsite(file=str(app_file), line=12, function="list_orders")
    cs_test = SqlCallsite(file=str(test_file), line=20, function="test_list")
    cs_migrate = SqlCallsite(file=pgdorm_migrate_file, line=50, function="introspect")
    cs_doctor = SqlCallsite(file=pgdorm_doctor_file, line=147, function="doctor")

    # sources=("pgdorm",): attributes migrate + doctor, excludes tests & myapp
    rec_pgdorm = SqlCoverageRecorder(sources=("pgdorm",))
    assert rec_pgdorm._match_callsites(cs_migrate, None) == (cs_migrate,)
    assert rec_pgdorm._match_callsites(cs_doctor, None) == (cs_doctor,)
    assert rec_pgdorm._match_callsites(cs_test, None) is None
    assert rec_pgdorm._match_callsites(cs_app, None) is None
    assert rec_pgdorm._match_callsites(None, None) is None

    # sources=("pgdorm.migrate",): attributes migrate only, excludes doctor
    rec_migrate = SqlCoverageRecorder(sources=("pgdorm.migrate",))
    assert rec_migrate._match_callsites(cs_migrate, None) == (cs_migrate,)
    assert rec_migrate._match_callsites(cs_doctor, None) is None

    # sources=(str(app_dir),): attributes myapp/, excludes tests & pgdorm; catches hoisted def_cs
    rec_app = SqlCoverageRecorder(sources=(str(app_dir), str(app_dir)))
    assert rec_app._match_callsites(cs_app, None) == (cs_app,)
    assert rec_app._match_callsites(cs_test, None) is None
    assert rec_app._match_callsites(cs_migrate, None) is None
    assert rec_app._match_callsites(cs_test, cs_app) == (cs_app,)

    # Default sources=(), include_internal=False: excludes pgdorm, includes app & tests
    rec_default = SqlCoverageRecorder()
    assert rec_default._match_callsites(cs_app, None) == (cs_app,)
    assert rec_default._match_callsites(cs_test, None) == (cs_test,)
    assert rec_default._match_callsites(cs_migrate, None) is None
    assert rec_default._match_callsites(None, None) == ()

    # include_internal=True: includes pgdorm too
    rec_all = SqlCoverageRecorder(include_internal=True)
    assert rec_all._match_callsites(cs_migrate, None) == (cs_migrate,)
    assert rec_all._match_callsites(cs_doctor, None) == (cs_doctor,)

    # Unresolvable / single-module / built-in / invalid-name sources resolve cleanly
    rec_missing = SqlCoverageRecorder(sources=("nonexistent_pkg_xyz_999", "bad..mod", "sys"))
    assert rec_missing._match_callsites(cs_test, None) is None
    rec_enums = SqlCoverageRecorder(sources=("pgdorm.enums",))
    enums_file = str((Path(pg.__file__).resolve().parent / "enums.py").resolve())
    cs_enums = SqlCallsite(file=enums_file, line=1, function="x")
    assert rec_enums._match_callsites(cs_enums, None) == (cs_enums,)

    # Context manager & idempotent session install/uninstall/replace
    rec_default.__exit__(None, None, None)  # no-op when not entered
    with rec_default as entered:
        assert entered is rec_default
        assert rec_default.report() == SqlCoverageReport()
        rec_default.reset()

    rec_a = SqlCoverageRecorder()
    rec_b = SqlCoverageRecorder()
    rec_a.install_session()
    rec_a.install_session()  # idempotent
    rec_b.install_session()  # replaces rec_a cleanly
    rec_a.uninstall_session()  # already uninstalled -> no-op
    rec_b.uninstall_session()
    rec_b.uninstall_session()  # idempotent


def test_extract_not_null_cols_all_statement_shapes() -> None:
    guest_cols = table_not_null_cols(Guest)
    assert guest_cols[0] == "guest_id"
    assert "email" in guest_cols
    assert "phone" not in guest_cols  # nullable column excluded

    # StageGuestFeed is temp=True (schema=None)
    stage_map = dict(extract_not_null_cols(pg.select(StageGuestFeed)))
    assert "stage_guest_feed" in stage_map

    # Aliased select + join + semi_join + subqueries in WHERE
    r_alias = Room.alias("r")
    sub_guest = pg.select(Guest).where(Guest.guest_id == Booking.primary_guest_id)
    sel = (
        pg.select(r_alias)
        .join(Dormitory, on=(r_alias.dormitory_id == Dormitory.dormitory_id))
        .semi_join(Booking, on=(Booking.dormitory_id == r_alias.dormitory_id))
        .where(pg.exists(sub_guest))
    )
    sel_map = dict(extract_not_null_cols(sel))
    assert "r" in sel_map
    assert "room" in sel_map
    assert "ops.room" in sel_map
    assert "dormitory" in sel_map
    assert "booking" in sel_map
    assert "guest" in sel_map

    # CTE (including shared & recursive) + WithQuery + WriteWithQuery
    base_cte = pg.cte("active_rooms", pg.select(Room).where(Room.max_guests > 0))
    cte_union = pg.union(pg.select(base_cte), pg.select(base_cte))
    assert "room" in dict(extract_not_null_cols(cte_union))

    rec_cte = pg.recursive_cte(
        "region_tree",
        pg.select(Region),
        lambda r: pg.select(Region).join_cte(r, Region.region_id, r[Region.region_id]),
    )
    wq = pg.with_(rec_cte, query=pg.select(rec_cte))
    assert "region" in dict(extract_not_null_cols(wq))

    wcte = pg.cte("del_rooms", pg.delete(Room).where(Room.room_id == 1).returning(Room.room_id))
    wwq = pg.with_(wcte, query=pg.select(wcte))
    assert "room" in dict(extract_not_null_cols(wwq))

    # Lateral subquery + asof_join + knn_join
    lat_sub = lateral(
        pg.select(Booking).where(Booking.dormitory_id == Room.dormitory_id), alias="b"
    )
    lat_q = pg.select(Room).join_lateral(lat_sub)
    assert {"room", "booking"} <= set(dict(extract_not_null_cols(lat_q)))

    asof_q = pg.select(Booking).asof_join(
        DoorEvent,
        on_at=(Booking.created_at, DoorEvent.scanned_at),
        by=(Booking.dormitory_id, DoorEvent.dormitory_id),
    )
    assert {"booking", "door_event"} <= set(dict(extract_not_null_cols(asof_q)))

    knn_q = pg.select(Booking).knn_join(
        DoorEvent,
        on_at=(Booking.created_at, DoorEvent.scanned_at),
        by=(Booking.dormitory_id, DoorEvent.dormitory_id),
        k=2,
    )
    assert {"booking", "door_event"} <= set(dict(extract_not_null_cols(knn_q)))

    # DML statements: Insert, InsertMany, InsertFromSelect, Update, Delete, Merge
    ins = pg.insert(Region).values(Region(code="eu", name="Europe")).returning(Region)
    assert "region" in dict(extract_not_null_cols(ins))

    ins_many = pg.insert_many(Region, [Region(code="eu", name="Europe")])
    assert "region" in dict(extract_not_null_cols(ins_many))

    ins_sel = pg.insert(StageGuestFeed).from_select(
        pg.select(Guest).columns(
            Guest.email, Guest.first_name, Guest.last_name, Guest.species_type_id
        ),
        columns=(
            StageGuestFeed.email,
            StageGuestFeed.first_name,
            StageGuestFeed.last_name,
            StageGuestFeed.species_type_id,
        ),
    )
    assert {"stage_guest_feed", "guest"} <= set(dict(extract_not_null_cols(ins_sel)))

    upd_tbl = pg.update(Room).from_(Dormitory).set(max_guests=2).where(Room.room_id == 1)
    assert {"room", "dormitory"} <= set(dict(extract_not_null_cols(upd_tbl)))

    upd_cte = pg.update(Room).from_(base_cte).set(max_guests=2).where(Room.room_id == 1)
    assert "room" in dict(extract_not_null_cols(upd_cte))

    del_tbl = pg.delete(Task).using(Room).where(Task.room_id == Room.room_id)
    assert {"task", "room"} <= set(dict(extract_not_null_cols(del_tbl)))

    del_wcte = pg.delete(Task).using(wcte).where(Task.room_id == wcte[Room.room_id])
    assert "task" in dict(extract_not_null_cols(del_wcte))

    m_none = pg.merge(Guest)
    assert "guest" in dict(extract_not_null_cols(m_none))

    m_tbl = pg.merge(Guest).using(StageGuestFeed)
    assert {"guest", "stage_guest_feed"} <= set(dict(extract_not_null_cols(m_tbl)))

    m_unnest = pg.merge(Guest).using_rows(
        [
            StageGuestFeed(
                email="dumbo@dorm.example",
                first_name="Dumbo",
                last_name="Trunk",
                species_type_id=Species.SAVANNA,
            )
        ]
    )
    assert {"guest", "stage_guest_feed"} <= set(dict(extract_not_null_cols(m_unnest)))

    m_sel = pg.merge(Guest).using(pg.select(StageGuestFeed))
    assert {"guest", "stage_guest_feed"} <= set(dict(extract_not_null_cols(m_sel)))

    # PreparedQuery callsite & BoundQuery unwrapping
    pq_fn = prepare(lambda min_g: pg.select(Room).where(Room.max_guests > min_g))
    bound_fn = pq_fn.bind(2)
    assert bound_fn._cov_def_callsite is not None
    assert bound_fn._cov_def_callsite[0].endswith("test_sql_coverage_unit.py")
    assert "room" in dict(extract_not_null_cols(bound_fn))

    pq_stmt = prepare(pg.select(Room).where(Room.max_guests > pg.param("min_g", int)))
    assert pq_stmt.param_names == ("min_g",)
    assert "max_guests" in pq_stmt.sql
    bound_stmt = pq_stmt.bind(min_g=2)
    assert bound_stmt._bound_hydrate_cls is Room
    assert bound_stmt._compile_bound(search_path="alt_schema").sql
    assert bound_stmt._cov_def_callsite is not None
    assert bound_stmt._cov_def_callsite[0].endswith("test_sql_coverage_unit.py")
    assert "room" in dict(extract_not_null_cols(bound_stmt))

    pq_dml = prepare(pg.delete(Task).where(Task.task_id == pg.param("tid", int)))
    bound_dml = pq_dml.bind(1)
    assert bound_dml._cov_def_callsite is not None
    with pytest.raises(TypeError, match="at most 1 positional"):
        pq_dml.bind(1, 2)
    with pytest.raises(TypeError, match="multiple values for parameter"):
        pq_dml.bind(1, tid=2)
    with pytest.raises(TypeError, match=r"does not support \*args or \*\*kwargs"):
        prepare(lambda *_args: pg.select(Room))


def test_sql_cov_internal_edge_branches() -> None:
    import importlib

    sql_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov")
    sch_mod = importlib.import_module("pgdorm.runtime._sql_cov_schema")
    # cols_for_tables with schema-qualified and schema-less tables
    nn_map = dict(sch_mod.cols_for_tables((Region, StageGuestFeed), pg.query.table_not_null_cols))
    assert "region" in nn_map
    assert "stage_guest_feed" in nn_map
    rng_map = dict(sch_mod.cols_for_tables((Booking, StageGuestFeed), pg.query.table_range_cols))
    assert rng_map["booking"] == ("stay",)
    assert rng_map["desk.booking"] == ("stay",)
    assert rng_map["stage_guest_feed"] == ()

    # _MutableQueryEntry op_tag backfill and probe_error recording
    entry = sql_cov_mod._MutableQueryEntry(
        sql_cov_mod._EntryMeta(
            shape_hash="0123456789abcdef",
            sql="SELECT 1",
            op_tag=None,
            branches=(),
            unprobeable_reason=None,
        )
    )
    entry.record(op_tag="late.tag", callsites=(), hits=None, probe_error="probe boom")
    frozen = entry.freeze(root_path=Path.cwd())
    assert frozen.op_tag == "late.tag"
    assert frozen.probe_errors == ("probe boom",)

    # capture_probe_sql=True + explicit root
    rec_probe = SqlCoverageRecorder(capture_probe_sql=True, root=Path.cwd())
    assert rec_probe._capture_probe_sql is True

    # prepare_query_probe returns (compiled, None) when no recorder is active
    from pgdorm.query import compile_statement

    compiled = compile_statement(pg.select(Region))
    probed, pending = sql_cov_mod.prepare_query_probe(pg.select(Region), compiled)
    assert probed is compiled
    assert pending is None

    # Record a probe with capture_probe_sql=True to exercise probe_sql/probe_timing capture path
    with rec_probe:
        _, pending_cap = sql_cov_mod.prepare_query_probe(pg.select(Region), compiled)
        assert pending_cap is not None
        rec_probe._record_probe(pending_cap, pending_cap.targets[0][1], [], None)
        rep_cap = rec_probe.report()
        assert rep_cap.root is not None
        assert len(rep_cap.queries) == 1


def test_deterministic_xdist_merge_and_exporters_lcov_cobertura_codequality(
    tmp_path: Path,
) -> None:
    import json
    import xml.etree.ElementTree as ET

    root_dir = tmp_path / "repo"
    (root_dir / "app" / "sub").mkdir(parents=True)
    app_file = (root_dir / "app" / "sub" / "orders.py").resolve()
    app_file.write_text("# orders\n", encoding="utf-8")

    # 4 decisions on one query:
    #   d0 (2 outcomes -> jump): 1/2 hit ("always true")
    #   d1 (3 outcomes -> switch): 1/3 hit ("always false")
    #   d2 (3 outcomes -> switch): 2/3 hit (no "always" suffix)
    #   d3 (2 outcomes -> jump): 0/2 hit ("never evaluated")
    branches_q1 = (
        _make_branch(0, kind=SqlBranchKind.WHERE_PREDICATE, outcome="true", decision_id=0),
        _make_branch(1, kind=SqlBranchKind.WHERE_PREDICATE, outcome="false", decision_id=0),
        _make_branch(2, kind=SqlBranchKind.CASE_PREDICATE, outcome="true", decision_id=1),
        _make_branch(3, kind=SqlBranchKind.CASE_PREDICATE, outcome="false", decision_id=1),
        _make_branch(4, kind=SqlBranchKind.CASE_PREDICATE, outcome="unknown", decision_id=1),
        _make_branch(5, kind=SqlBranchKind.CASE_ARM, outcome="when[0]", decision_id=2),
        _make_branch(6, kind=SqlBranchKind.CASE_ARM, outcome="when[1]", decision_id=2),
        _make_branch(7, kind=SqlBranchKind.CASE_ARM, outcome="else", decision_id=2),
        _make_branch(8, kind=SqlBranchKind.JOIN_PREDICATE, outcome="true", decision_id=3),
        _make_branch(9, kind=SqlBranchKind.JOIN_PREDICATE, outcome="false", decision_id=3),
    )
    cs_def = SqlCallsite(file=str(app_file), line=42, function="list_orders", is_definition=True)
    cs_caller_a = SqlCallsite(file=str(root_dir / "a_test.py"), line=9, function="test_a")
    cs_caller_same = SqlCallsite(file=str(app_file), line=42, function="list_orders")

    q1_a = SqlQueryCoverage(
        shape_hash="aaa1111111111111",
        sql="SELECT 1",
        op_tag="orders.z_tag",
        callsites=(cs_caller_a, cs_caller_same),
        branches=branches_q1,
        hit_mask=(1 << 0) | (1 << 5),
        hit_counts=(2, 0, 0, 0, 0, 1, 0, 0, 0, 0),
        executions=2,
        probe_sql="SELECT ARRAY[true]",
        probe_timing="read_only",
        probe_errors=("err_b",),
    )
    q1_b = SqlQueryCoverage(
        shape_hash="aaa1111111111111",
        sql="SELECT 1",
        op_tag="orders.a_tag",
        callsites=(cs_def,),
        branches=branches_q1,
        hit_mask=(1 << 3) | (1 << 7),
        hit_counts=(0, 0, 0, 3, 0, 0, 0, 1, 0, 0),
        executions=1,
        probe_sql="SELECT ARRAY[true]",
        probe_timing="read_only",
        probe_errors=("err_a",),
    )

    # Second query folded onto the SAME (app/sub/orders.py, line 42)
    q2_same_line = SqlQueryCoverage(
        shape_hash="bbb2222222222222",
        sql="SELECT 2",
        callsites=(cs_def,),
        branches=(
            _make_branch(0, kind=SqlBranchKind.WHERE_PREDICATE, outcome="true", decision_id=0),
            _make_branch(1, kind=SqlBranchKind.WHERE_PREDICATE, outcome="false", decision_id=0),
        ),
        hit_mask=0b01,
        hit_counts=(1, 0),
        executions=1,
    )
    # Root-level file + 0 executions + XML special characters in sql_fragment
    q3_root_unexec = SqlQueryCoverage(
        shape_hash="ccc3333333333333",
        sql="SELECT 3",
        callsites=(SqlCallsite(file="top.py", line=7, function="run_top"),),
        branches=(
            SqlBranch(
                branch_id="b0",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="true",
                sql_fragment="x < 10 & y > 0",
                description="x < 10",
                decision_id=0,
            ),
            SqlBranch(
                branch_id="b1",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="false",
                sql_fragment="x < 10 & y > 0",
                description="not (x < 10)",
                decision_id=0,
            ),
        ),
        hit_mask=0,
        hit_counts=(0, 0),
        executions=0,
    )
    # Full coverage query in same file on another line
    q4_full = SqlQueryCoverage(
        shape_hash="ddd4444444444444",
        sql="SELECT 4",
        callsites=(SqlCallsite(file=r"app\sub\orders.py", line=80, function="count_orders"),),
        branches=(
            _make_branch(0, outcome="true", decision_id=0),
            _make_branch(1, outcome="false", decision_id=0),
        ),
        hit_mask=0b11,
        hit_counts=(4, 2),
        executions=6,
    )
    # Unprobeable, branchless, and unattributed queries (must be excluded from exporters)
    q_skip_unp = SqlQueryCoverage(
        shape_hash="eee5555555555555",
        sql="SELECT random()",
        callsites=(cs_def,),
        executions=1,
        unprobeable_reason="volatile_function:random",
    )
    q_skip_branchless = SqlQueryCoverage(
        shape_hash="fff6666666666666",
        sql="SELECT 1",
        callsites=(cs_def,),
        executions=1,
    )
    q_skip_unattr = SqlQueryCoverage(
        shape_hash="9997777777777777",
        sql="SELECT 1",
        branches=(_make_branch(0, outcome="true", decision_id=0),),
        hit_mask=1,
        hit_counts=(1,),
        executions=1,
    )

    rep_a = SqlCoverageReport(
        queries=(q1_a, q3_root_unexec, q_skip_unp, q_skip_unattr),
        root=str(root_dir),
    )
    rep_b = SqlCoverageReport(
        queries=(q1_b, q2_same_line, q4_full, q_skip_branchless),
        root=str(root_dir),
    )

    ab = rep_a.merge(rep_b)
    ba = rep_b.merge(rep_a)
    assert ab == ba
    assert ab.to_json() == ba.to_json()
    assert ab.to_lcov(base_dir=root_dir) == ba.to_lcov(base_dir=root_dir)
    assert ab.to_cobertura(base_dir=root_dir) == ba.to_cobertura(base_dir=root_dir)
    assert ab.to_codequality(base_dir=root_dir) == ba.to_codequality(base_dir=root_dir)
    assert ab.format_term(base_dir=root_dir) == ba.format_term(base_dir=root_dir)

    # Verify def_cs-first canonicalization & commutative tie-breaking
    merged_q1 = next(q for q in ab.queries if q.shape_hash == "aaa1111111111111")
    assert merged_q1.callsites[0] == cs_def
    assert merged_q1.op_tag == "orders.a_tag"
    assert merged_q1.probe_errors == ("err_a", "err_b")
    assert merged_q1.probe_sql == "SELECT ARRAY[true]"
    assert merged_q1.probe_timing == "read_only"

    # JSON round-trip preserves is_definition, decision_id, probe_sql, probe_timing, root
    rt = SqlCoverageReport.from_json(ab.to_json())
    assert rt == ab

    # Empty hit_counts fallback uses hit_mask bit (1 if hit else 0)
    from dataclasses import replace

    no_counts_lcov = SqlCoverageReport(queries=(replace(q2_same_line, hit_counts=()),)).to_lcov(
        base_dir=root_dir
    )
    assert "BRDA:42,0,0,1" in no_counts_lcov
    assert "BRDA:42,0,1,0" in no_counts_lcov

    # Empty report exports
    empty = SqlCoverageReport()
    assert empty.to_lcov() == ""
    assert json.loads(empty.to_codequality()) == []
    empty_xml = ET.fromstring(empty.to_cobertura().split("\n", 2)[2])  # noqa: S314 — parses trusted in-process Cobertura XML output
    assert empty_xml.attrib["line-rate"] == "1"
    assert empty_xml.attrib["branch-rate"] == "1"
    assert [s.text for s in empty_xml.findall("./sources/source")] == ["."]

    # LCOV verification: primary callsite only, line 42 folded (3+1=4 execs, 5 blocks)
    lcov_text = ab.to_lcov(base_dir=root_dir)
    assert "SF:app/sub/orders.py" in lcov_text
    assert f"SF:{(root_dir / 'app/sub/orders.py').as_posix()}" in ab.to_lcov(
        base_dir=Path("/nonexistent-other-root")
    )
    assert "SF:top.py" in lcov_text
    assert "SF:a_test.py" not in lcov_text
    assert "DA:42,4" in lcov_text
    assert "DA:7,0" in lcov_text
    assert "BRDA:7,0,0,-" in lcov_text
    assert "BRDA:42,4,0,1" in lcov_text  # q2 folded as block 4 on line 42
    assert "BRDA:42,4,1,0" in lcov_text
    assert "BRF:14" in lcov_text  # 10 (q1) + 2 (q2) + 2 (q4)
    assert "BRH:7" in lcov_text  # 4 (q1) + 1 (q2) + 2 (q4)

    # Cobertura verification: strict coverage-04.dtd (<methods> before <lines>, jump/switch)
    cob_text = ab.to_cobertura(base_dir=root_dir, timestamp=1700000000)
    assert "coverage-04.dtd" in cob_text
    cob_root = ET.fromstring(cob_text.split("\n", 2)[2])  # noqa: S314 — parses trusted in-process Cobertura XML output
    assert cob_root.attrib["timestamp"] == "1700000000"
    assert cob_root.attrib["branches-covered"] == "7"
    assert cob_root.attrib["branches-valid"] == "16"  # 14 (orders.py) + 2 (top.py)
    pkgs = {p.attrib["name"]: p for p in cob_root.findall("./packages/package")}
    assert set(pkgs) == {".", "app.sub"}
    orders_cls = pkgs["app.sub"].find("./classes/class")
    assert orders_cls is not None
    assert [child.tag for child in orders_cls] == ["methods", "lines"]
    line42 = orders_cls.find("./lines/line[@number='42']")
    assert line42 is not None
    assert line42.attrib["hits"] == "4"
    assert line42.attrib["condition-coverage"] == "41% (5/12)"
    conds = line42.findall("./conditions/condition")
    assert [(c.attrib["number"], c.attrib["type"], c.attrib["coverage"]) for c in conds] == [
        ("0", "jump", "50%"),
        ("1", "switch", "33%"),
        ("2", "switch", "66%"),
        ("3", "jump", "0%"),
        ("4", "jump", "50%"),
    ]

    # Cobertura rate clamping (0.0001..0.9999) and stale root fallback
    import importlib

    rep_mod = importlib.import_module("pgdorm.runtime._sql_cov_report")
    exp_mod = importlib.import_module("pgdorm.runtime._sql_cov_export")
    assert exp_mod._cobertura_rate(0, 0) == "1"
    assert exp_mod._cobertura_rate(2, 2) == "1"
    assert exp_mod._cobertura_rate(0, 2) == "0"
    assert exp_mod._cobertura_rate(19999, 20000) == "0.9999"
    assert exp_mod._cobertura_rate(1, 100000) == "0.0001"
    assert rep_mod._resolve_base_dir(None, str(root_dir)) == root_dir.resolve()
    assert rep_mod._resolve_base_dir(None, "/nonexistent/stale/runner/root") == Path.cwd().resolve()

    # Code Quality verification: GitLab Free schema + 32-char SHA-256 fingerprints + diagnoses
    cq_items = json.loads(ab.to_codequality(base_dir=root_dir))
    assert len(cq_items) == 10  # 6 missed in q1 + 1 missed in q2 + 2 missed in q3 + 1 unack skip
    assert all(len(item["fingerprint"]) == 32 for item in cq_items)
    branch_items = [
        item for item in cq_items if item["check_name"] != "pgdorm.sql_coverage.unprobeable"
    ]
    unp_items = [
        item for item in cq_items if item["check_name"] == "pgdorm.sql_coverage.unprobeable"
    ]
    assert len(branch_items) == 9
    assert all(item["severity"] == "minor" for item in branch_items)
    assert len(unp_items) == 1
    assert unp_items[0]["severity"] == "major"
    assert "volatile_function:random" in unp_items[0]["description"]
    descs = [item["description"] for item in branch_items]
    assert any("always true" in d for d in descs)
    assert any("always false" in d for d in descs)
    assert any("never evaluated" in d for d in descs)
    assert any("case_arm:when[1]): col_6 > 0" in d for d in descs)  # 2+ hit outcomes -> no "always"
    # 100% covered report and acknowledged unprobeable queries produce []
    q_ack_unp = SqlQueryCoverage(
        shape_hash="ackskip0000000001",
        sql="SELECT uuidv7()",
        callsites=(cs_def,),
        executions=1,
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason="live health probe",
    )
    assert (
        json.loads(
            SqlCoverageReport(queries=(q4_full, q_ack_unp)).to_codequality(base_dir=root_dir)
        )
        == []
    )


def test_inspect_coverage_zero_docker_verifiable_and_all_skip_reasons() -> None:

    from pgdorm.testing import inspect_coverage as testing_inspect_coverage

    assert pg.inspect_coverage is testing_inspect_coverage

    # Verifiable SELECT with WHERE branches
    sel = pg.select(Guest).where(Guest.peanut_points > 10).tag("desk.vip_guests")
    cov_sel = pg.inspect_coverage(sel)
    assert cov_sel.is_probeable is True
    assert cov_sel.unprobeable_reason is None
    assert cov_sel.unprobeable_ack_reason is None
    assert cov_sel.op_tag == "desk.vip_guests"
    assert cov_sel.executions == 0
    assert len(cov_sel.branches) >= 2
    assert cov_sel.hit_counts == (0,) * len(cov_sel.branches)
    assert cov_sel.probe_sql is not None
    assert cov_sel.probe_timing == "read_only"

    # Branchless SELECT -> probe_sql=None, probe_timing=None
    cov_branchless = pg.inspect_coverage(pg.select(Region))
    assert cov_branchless.is_probeable is True
    assert cov_branchless.branches == ()
    assert cov_branchless.probe_sql is None
    assert cov_branchless.probe_timing is None

    # Verifiable UPDATE, MERGE, SetOp, WithQuery, Returning
    upd = pg.update(Guest).set(peanut_points=10).where(Guest.guest_id == 1)
    cov_upd = pg.inspect_coverage(upd)
    assert cov_upd.is_probeable is True
    assert cov_upd.probe_timing == "before_main"
    assert any(b.kind is SqlBranchKind.DML_MATCH for b in cov_upd.branches)

    cov_ret = pg.inspect_coverage(upd.returning(Guest.guest_id))
    assert cov_ret.is_probeable is True
    assert len(cov_ret.branches) == len(cov_upd.branches)

    mrg = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
    )
    assert pg.inspect_coverage(mrg).is_probeable is True

    set_op = pg.union_all(
        pg.select(Region).where(Region.code == "EU"),
        pg.select(Region).where(Region.code == "NA"),
    )
    assert pg.inspect_coverage(set_op).is_probeable is True

    read_cte = pg.cte("eu_regions", pg.select(Region).where(Region.code == "EU"))
    cov_with = pg.inspect_coverage(
        pg.with_(read_cte, query=pg.select(read_cte).columns(read_cte[Region.region_id]))
    )
    assert cov_with.is_probeable is True

    # Un-bound PreparedQuery and BoundQuery preserve branches and allow_unprobeable
    prep = prepare(
        lambda min_pts: (
            pg.select(Guest)
            .where(Guest.peanut_points >= min_pts)
            .allow_unprobeable(reason="  stale check  ")
        )
    )
    cov_prep = pg.inspect_coverage(prep)
    assert cov_prep.is_probeable is True
    assert len(cov_prep.branches) >= 2
    assert cov_prep.unprobeable_ack_reason == "stale check"
    cov_bound = pg.inspect_coverage(prep.bind(min_pts=25))
    assert cov_bound.shape_hash == cov_prep.shape_hash
    assert cov_bound.unprobeable_ack_reason == "stale check"

    # All 5 ProbeSkipReason kinds
    wcte = pg.cte(
        "bumped",
        pg.update(Guest)
        .set(peanut_points=Guest.peanut_points + 1)
        .where(Guest.guest_id == 1)
        .returning(Guest.guest_id),
    )
    cov_wcte = pg.inspect_coverage(
        pg.with_(wcte, query=pg.select(wcte).columns(wcte[Guest.guest_id])).allow_unprobeable(
            reason="atomic bump"
        )
    )
    assert cov_wcte.is_probeable is False
    assert cov_wcte.unprobeable_reason == "writable_cte"
    assert cov_wcte.unprobeable_ack_reason == "atomic bump"

    cov_vol = pg.inspect_coverage(pg.select_expr(pg.func("uuidv7")))
    assert cov_vol.is_probeable is False
    assert cov_vol.unprobeable_reason == "volatile_function:uuidv7"

    cov_srf = pg.inspect_coverage(pg.select_expr(pg.func("generate_series", 1, 3)))
    assert cov_srf.is_probeable is False
    assert cov_srf.unprobeable_reason == "set_returning_expr:generate_series"

    cov_skip = pg.inspect_coverage(
        pg.select(Task).where(Task.done.is_false()).for_update(skip_locked=True)
    )
    assert cov_skip.is_probeable is False
    assert cov_skip.unprobeable_reason == "skip_locked"

    cov_ack = pg.inspect_coverage(
        pg.select(Task)
        .where(Task.done.is_false())
        .for_update(skip_locked=True)
        .allow_unprobeable(reason="worker queue claim")
    )
    assert cov_ack.is_probeable is False
    assert cov_ack.unprobeable_reason == "skip_locked"
    assert cov_ack.unprobeable_ack_reason == "worker queue claim"


def test_allow_unprobeable_all_builders_wrappers_and_validation() -> None:
    from dataclasses import dataclass

    from pgdorm.query import extract_unprobeable_ack_reason

    @dataclass
    class _IdRow:
        guest_id: int

    # Empty or whitespace-only reason raises QueryBuildError
    for bad in ("", "   ", "\t\n"):
        with pytest.raises(pg.QueryBuildError, match="non-empty reason"):
            pg.select(Region).allow_unprobeable(reason=bad)

    assert extract_unprobeable_ack_reason(None) is None

    # ShapeHash & SQL are 100% invariant under .allow_unprobeable(...)
    base_q = pg.select(Guest).where(Guest.peanut_points > 5)
    ack_q = base_q.allow_unprobeable(reason="  trimmed reason  ")
    c_base = pg.compile(base_q)
    c_ack = pg.compile(ack_q)
    assert c_base.sql == c_ack.sql
    assert c_base.shape_hash == c_ack.shape_hash
    assert extract_unprobeable_ack_reason(ack_q) == "trimmed reason"

    # All 12 builder classes + Returning (before/after) + Insert.from_select + WriteWithQuery.into
    sample_region = Region(code="EU", name="Europe")
    wcte = pg.cte(
        "w",
        pg.update(Guest).set(peanut_points=1).where(Guest.guest_id == 1).returning(Guest.guest_id),
    )
    rcte = pg.cte("r", pg.select(Region))

    builders: list[pg.Executable[object]] = [
        pg.select(Region).allow_unprobeable(reason="sel"),
        pg.union_all(pg.select(Region), pg.select(Region)).allow_unprobeable(reason="setop"),
        pg.with_(rcte, query=pg.select(rcte)).allow_unprobeable(reason="with"),
        pg.with_(wcte, query=pg.select(wcte)).allow_unprobeable(reason="wwith").into(_IdRow),
        pg.insert(Region).values(sample_region).allow_unprobeable(reason="ins"),
        pg.insert_many(Region, [sample_region]).allow_unprobeable(reason="insm"),
        pg.insert(Region)
        .allow_unprobeable(reason="ins_from_sel")
        .from_select(
            pg.select(Region).columns(Region.code, Region.name), [Region.code, Region.name]
        ),
        pg.update(Region).set(name="X").where(Region.code == "EU").allow_unprobeable(reason="upd"),
        pg.delete(Region).where(Region.code == "EU").allow_unprobeable(reason="del"),
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
        .allow_unprobeable(reason="mrg"),
        # Returning before & after .allow_unprobeable
        pg.update(Region)
        .set(name="X")
        .where(Region.code == "EU")
        .allow_unprobeable(reason="before_ret")
        .returning(Region.code),
        pg.update(Region)
        .set(name="X")
        .where(Region.code == "EU")
        .returning(Region.code)
        .allow_unprobeable(reason="after_ret"),
        pg.insert(MudBath)
        .values(MudBath(bath_id=1, mud_temp_c=38))
        .returning(MudBath.mud_bath_id)
        .allow_unprobeable(reason="ins_ret"),
    ]
    for b in builders:
        assert extract_unprobeable_ack_reason(b) is not None


def test_fail_closed_ack_merge_stale_acks_and_json_compat() -> None:
    import importlib
    import json

    sql_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov")
    cs = SqlCallsite(file="app/jobs.py", line=12, function="claim_job")

    # 1. Fail-closed merge algebra in SqlCoverageReport.merge
    q_none = SqlQueryCoverage(
        shape_hash="skip000000000001",
        sql="SELECT uuidv7()",
        callsites=(cs,),
        executions=1,
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason=None,
    )
    q_ack_a = SqlQueryCoverage(
        shape_hash="skip000000000001",
        sql="SELECT uuidv7()",
        callsites=(cs,),
        executions=1,
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason="alpha reason",
    )
    q_ack_b = SqlQueryCoverage(
        shape_hash="skip000000000001",
        sql="SELECT uuidv7()",
        callsites=(cs,),
        executions=1,
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason="beta reason",
    )
    r_none = SqlCoverageReport(queries=(q_none,))
    r_a = SqlCoverageReport(queries=(q_ack_a,))
    r_b = SqlCoverageReport(queries=(q_ack_b,))

    # Fail-closed algebra: None ⊕ X = None; Some(b) ⊕ Some(a) = Some("alpha reason")
    assert r_none.merge(r_none).queries[0].unprobeable_ack_reason is None
    assert r_none.merge(r_a).queries[0].unprobeable_ack_reason is None
    assert r_a.merge(r_none).queries[0].unprobeable_ack_reason is None
    assert r_b.merge(r_a).queries[0].unprobeable_ack_reason == "alpha reason"
    assert r_a.merge(r_b).queries[0].unprobeable_ack_reason == "alpha reason"

    # Commutativity across JSON, CodeQuality, and format_term
    assert r_a.merge(r_none).to_json() == r_none.merge(r_a).to_json()
    assert r_a.merge(r_none).to_codequality() == r_none.merge(r_a).to_codequality()
    assert r_a.merge(r_none).format_term() == r_none.merge(r_a).format_term()

    # 2. Fail-closed merge in _MutableQueryEntry.record
    entry = sql_cov_mod._MutableQueryEntry(
        sql_cov_mod._EntryMeta(
            shape_hash="m000000000000001",
            sql="SELECT uuidv7()",
            op_tag=None,
            branches=(),
            unprobeable_reason="volatile_function:uuidv7",
            unprobeable_ack_reason="beta",
        )
    )
    entry.record(
        op_tag=None, callsites=(cs,), hits=None, probe_error=None, unprobeable_ack_reason="beta"
    )
    assert entry.unprobeable_ack_reason == "beta"
    entry.record(
        op_tag=None, callsites=(cs,), hits=None, probe_error=None, unprobeable_ack_reason="alpha"
    )
    assert entry.unprobeable_ack_reason == "alpha"
    entry.record(
        op_tag=None, callsites=(cs,), hits=None, probe_error=None, unprobeable_ack_reason=None
    )
    assert entry.unprobeable_ack_reason is None
    assert entry.freeze(root_path=Path.cwd()).unprobeable_ack_reason is None

    # 3. Report properties, format_term, non-fatal stale ack note, and JSON v1 backwards-compat
    q_stale = SqlQueryCoverage(
        shape_hash="stale00000000001",
        sql="SELECT region_id FROM core.region",
        callsites=(cs,),
        branches=(),
        executions=1,
        unprobeable_reason=None,
        unprobeable_ack_reason="old workaround",
    )
    rep = SqlCoverageReport(queries=(q_ack_a, q_stale))
    assert len(rep.acknowledged_unprobeable_queries) == 1
    assert rep.unacknowledged_unprobeable_queries == ()
    assert len(rep.stale_unprobeable_acks) == 1
    term = rep.format_term()
    assert "SKIP (ack: alpha reason)" in term
    assert "STALE_ACK" in term
    assert "old workaround" in term
    assert "1 unprobeable [0 unacknowledged]" in term

    term_unack = r_none.format_term()
    assert "SKIP (UNACKNOWLEDGED)" in term_unack
    assert "1 unprobeable [1 unacknowledged]" in term_unack

    payload = rep.to_payload()
    summary = payload["summary"]
    assert isinstance(summary, dict)
    assert summary["acknowledged_unprobeable_queries"] == 1
    assert summary["unacknowledged_unprobeable_queries"] == 0
    assert SqlCoverageReport.from_json(rep.to_json()) == rep

    # Backwards-compatible load of pre-v0.109.0 JSON lacking `unprobeable_ack_reason`
    legacy_payload = json.loads(r_none.to_json())
    del legacy_payload["queries"][0]["unprobeable_ack_reason"]
    loaded_legacy = SqlCoverageReport.from_payload(legacy_payload)
    assert loaded_legacy.queries[0].unprobeable_ack_reason is None
    assert len(loaded_legacy.unacknowledged_unprobeable_queries) == 1


def test_builtins_session_mutators_rejection() -> None:
    for banned in (
        "loread",
        "lowrite",
        "setseed",
        "pg_replication_origin_session_setup",
        "pg_replication_origin_session_reset",
        "lo_open",
        "public.dblink_connect",
    ):
        with pytest.raises(pg.QueryBuildError, match="mutates session state"):
            pg.func(banned)


def test_unprobeable_reason_and_payload_blank_validation() -> None:
    import importlib

    sql_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov")

    # Non-str and blank/whitespace reasons raise QueryBuildError on both builders and Returning.
    upd = pg.update(Guest).set(peanut_points=1).where(Guest.guest_id == 1)
    for bad in ("", "   ", "\t\n", None, 42):
        with pytest.raises(pg.QueryBuildError, match="non-empty reason"):
            pg.select(Region).allow_unprobeable(reason=bad)  # ty: ignore[invalid-argument-type]
        with pytest.raises(pg.QueryBuildError, match="non-empty reason"):
            upd.returning(Guest.guest_id).allow_unprobeable(
                reason=bad  # ty: ignore[invalid-argument-type]
            )

    # Blank or whitespace-only unprobeable_ack_reason / unprobeable_reason rejected in JSON payload.
    base_entry: dict[str, object] = {
        "shape_hash": "deadbeef00000001",
        "sql": "SELECT random()",
        "op_tag": None,
        "callsites": [],
        "branches": [],
        "hit_mask_hex": "0",
        "hit_counts": [],
        "executions": 1,
        "unprobeable_reason": "volatile_function:random",
        "unprobeable_ack_reason": "   ",
        "probe_errors": [],
    }
    with pytest.raises(ValueError, match="'unprobeable_ack_reason' must be a non-empty string"):
        SqlCoverageReport.from_payload({"schema_version": 1, "queries": [base_entry]})
    with pytest.raises(ValueError, match="'unprobeable_reason' must be a non-empty string"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {**base_entry, "unprobeable_reason": "  ", "unprobeable_ack_reason": None}
                ],
            }
        )
    # Surrounding whitespace on valid ack reason is normalized cleanly on load.
    trimmed_rep = SqlCoverageReport.from_payload(
        {
            "schema_version": 1,
            "queries": [{**base_entry, "unprobeable_ack_reason": "  valid ack  "}],
        }
    )
    assert trimmed_rep.queries[0].unprobeable_ack_reason == "valid ack"

    # prepare_query_probe(None, ...) fallback path with extra_tables remains covered.
    compiled = pg.query.compile_statement(pg.select(Region).where(Region.code == "EU"))
    with SqlCoverageRecorder() as rec:
        _, pending = sql_cov_mod.prepare_query_probe(None, compiled, extra_tables=(Region,))
        assert pending is not None
        sql_cov_mod.finish_probe(pending)
    assert len(rec.report().queries) == 1


def test_not_null_extraction_for_aliased_dml_and_projection_subqueries() -> None:
    import importlib

    get_pk_template = importlib.import_module("pgdorm.runtime._shortcuts").get_pk_template

    # 1. Update.from_(Table.alias) and Delete.using(Table.alias) include aliased NOT NULL columns.
    g_alias = Guest.alias("g2")
    upd_alias = (
        pg.update(Booking)
        .from_(g_alias)
        .set(reference_code="REF-1")
        .where((Booking.primary_guest_id == g_alias.guest_id) & (g_alias.email == "a@b.org"))
    )
    del_alias = (
        pg.delete(Booking)
        .using(g_alias)
        .where((Booking.primary_guest_id == g_alias.guest_id) & (g_alias.email == "a@b.org"))
    )
    for stmt in (upd_alias, del_alias):
        nn_tables = {tbl for tbl, _ in extract_not_null_cols(stmt)}
        assert {"booking", "guest", "g2"}.issubset(nn_tables)
        cov = pg.inspect_coverage(stmt)
        assert cov.is_probeable is True
        assert all(b.outcome != "unknown" for b in cov.branches)

    # 3. Uncorrelated scalar subquery in SELECT columns() (including .alias on subquery & carrier).
    sub_cnt = pg.select(Room).columns(pg.func("count", pg.lit(1))).where(Room.room_id > 2)
    scalar_expr = pg.subquery(sub_cnt).alias("room_cnt")
    carrier_expr = (pg.subquery(sub_cnt) + 1).alias("room_cnt_plus")
    sel_sub = pg.select(Dormitory).columns(Dormitory.code, scalar_expr, carrier_expr)
    nn_sub = {tbl for tbl, _ in extract_not_null_cols(sel_sub)}
    assert {"dormitory", "room"}.issubset(nn_sub)
    cov_sub = pg.inspect_coverage(sel_sub)
    assert cov_sub.is_probeable is True
    assert all(b.outcome != "unknown" for b in cov_sub.branches if "room_id" in b.sql_fragment)

    # Scalar subquery inside projection referencing a read CTE still hoists the CTE cleanly.
    rcte = pg.cte("active_rooms", pg.select(Room).where(Room.room_id > 0))
    sub_from_cte = pg.select(rcte).columns(pg.func("count", pg.lit(1)))
    hoisted_sel = pg.select(Dormitory).columns(Dormitory.code, pg.subquery(sub_from_cte).alias("c"))
    assert "WITH active_rooms AS" in pg.compile(hoisted_sel).sql

    # 3. get_pk_template returns the compiled Select statement with NOT NULL info.
    pk_col, pk_stmt, _ = get_pk_template(MudBath, None)
    assert pk_col.name == "mud_bath_id"
    assert "mud_bath" in {tbl for tbl, _ in extract_not_null_cols(pk_stmt)}


def test_inspect_coverage_flags_nested_unprobeable_constructs() -> None:
    q_skip = pg.select(Guest).where(Guest.guest_id == 1).for_update(skip_locked=True)
    nested_unprobeable = [
        (
            pg.union_all(pg.select(Guest).where(pg.func("random") > 0.5), pg.select(Guest)),
            "volatile_function:random",
        ),
        (pg.select(Booking).where(pg.exists(q_skip)), "skip_locked"),
        (
            pg.with_(
                c := pg.cte("locked_g", q_skip),
                query=pg.select(c).columns(c[Guest.guest_id]),
            ),
            "skip_locked",
        ),
        (
            pg.merge(Guest).using(q_skip).on(Guest.guest_id).when_matched_delete(),
            "skip_locked",
        ),
        (
            pg.select(Dormitory).columns(
                Dormitory.code,
                pg.subquery(
                    pg.select(Room).columns(Room.room_id).for_update(skip_locked=True).limit(1)
                ).alias("r"),
            ),
            "skip_locked",
        ),
        (
            pg.select(Booking).where(
                pg.in_subquery(
                    Booking.primary_guest_id,
                    pg.select(Guest).columns(Guest.guest_id).for_update(skip_locked=True),
                )
            ),
            "skip_locked",
        ),
        (
            pg.update(Guest)
            .set(peanut_points=1)
            .where(Guest.guest_id == 1)
            .returning(pg.func("random").alias("r")),
            "volatile_function:random",
        ),
        (pg.select(Guest).order_by(pg.func("random").asc()), "volatile_function:random"),
        (
            pg.select(Guest).columns(Guest.country).group_by(Guest.country, pg.func("random")),
            "volatile_function:random",
        ),
        (
            pg.select(Guest)
            .columns(Guest.country)
            .group_by(Guest.country)
            .having(pg.func("random") > 0.5),
            "volatile_function:random",
        ),
        (pg.select(Guest).distinct(pg.func("random")), "volatile_function:random"),
        (
            pg.select(Guest).columns(pg.func("count", pg.lit(1)).filter(pg.func("random") > 0.5)),
            "volatile_function:random",
        ),
        (
            pg.select(Guest).columns(pg.func("row_number").over(partition_by=[pg.func("random")])),
            "volatile_function:random",
        ),
        (
            pg.with_(
                pg.cte("w", pg.delete(Task).where(Task.task_id == 1).returning(Task.task_id)),
                query=pg.update(Guest).set(peanut_points=1).where(Guest.guest_id == 1),
            ),
            "writable_cte",
        ),
    ]
    for stmt, expected_reason in nested_unprobeable:
        cov = pg.inspect_coverage(stmt)
        assert cov.is_probeable is False
        assert cov.unprobeable_reason == expected_reason
        assert cov.unprobeable_ack_reason is None


def test_range_cols_srf_and_session_mutators_inspection() -> None:
    from datetime import date

    assert table_range_cols(Booking) == ("stay",)
    assert table_range_cols(Guest) == ()
    nn_cols, range_cols = extract_coverage_cols(pg.select(Booking))
    assert dict(range_cols)["booking"] == ("stay",)
    assert dict(range_cols)["desk.booking"] == ("stay",)
    assert "booking_id" in dict(nn_cols)["booking"]

    # Range lower()/upper() on NOT NULL Booking.stay must retain `unknown` via FFI range_cols.
    cov_range_lower = pg.inspect_coverage(
        pg.select(Booking).where(pg.func("lower", Booking.stay, returns=date) > date(2025, 1, 1))
    )
    assert cov_range_lower.is_probeable is True
    assert {
        b.outcome for b in cov_range_lower.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
    } == {"true", "false", "unknown"}

    # Text lower() on NOT NULL Guest.first_name still prunes `unknown`.
    cov_text_lower = pg.inspect_coverage(
        pg.select(Guest).where(pg.func("lower", Guest.first_name, returns=str) == "jumbo")
    )
    assert {
        b.outcome for b in cov_text_lower.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
    } == {"true", "false"}

    # Strict PG functions that can return NULL on non-null args must retain `unknown`.
    for expr in (
        pg.func("substring", Guest.first_name, "xyz", returns=str) == "a",
        pg.func("to_char", Booking.created_at, "YYYY", returns=str) == "2025",
    ):
        tbl = Booking if expr is not None and "created_at" in str(expr) else Guest
        cov = pg.inspect_coverage(pg.select(tbl).where(expr))
        assert cov.is_probeable is True
        if "is_not_null" not in str(expr) and "IS NOT NULL" not in cov.sql:
            assert "unknown" in {
                b.outcome for b in cov.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
            }

    # Deceptive STABLE xact-id inspectors are marked unprobeable.
    for xact_fn in ("pg_current_xact_id_if_assigned", "txid_current_if_assigned"):
        cov_x = pg.inspect_coverage(pg.select(Guest).where(pg.func(xact_fn).is_not_null()))
        assert cov_x.unprobeable_reason == f"volatile_function:{xact_fn}"

    # SRFs nested inside CASE / COALESCE / WHERE are marked set_returning_expr.
    for stmt, expected_fn in (
        (
            pg.select(Guest).columns(
                pg.case(
                    (Guest.peanut_points > 0, pg.func("generate_series", 1, 2)), else_=pg.lit(0)
                )
            ),
            "generate_series",
        ),
        (
            pg.select(Guest).columns(pg.coalesce(pg.func("generate_series", 1, 2), pg.lit(0))),
            "generate_series",
        ),
        (
            pg.select(Guest).where(pg.func("jsonb_object_keys", pg.to_jsonb(Guest)) == "x"),
            "jsonb_object_keys",
        ),
    ):
        assert pg.inspect_coverage(stmt).unprobeable_reason == f"set_returning_expr:{expected_fn}"

    # Session-state-mutating built-ins are rejected at query-build time.
    for bad_fn in ("loread", "lowrite", "setseed", "lo_open", "pg_catalog.lo_unlink"):
        with pytest.raises(pg.QueryBuildError, match="mutates session state"):
            pg.func(bad_fn, 1)

    cov_pg = pg.inspect_coverage(
        pg.select(Guest).where(pg.func("pg_catalog.lower", Guest.first_name, returns=str) == "a")
    )
    assert cov_pg.is_probeable is True


def test_assert_sql_cov_and_report_fail_on_probe_errors_by_default(tmp_path: Path) -> None:
    err_q = SqlQueryCoverage(
        shape_hash="e1e2e3e4e5e6e7e8",
        sql="SELECT 1",
        op_tag="probe.err",
        callsites=(SqlCallsite(file="app/q.py", line=10, function="run"),),
        branches=(_make_branch(0),),
        hit_mask=0b1,
        hit_counts=(1,),
        executions=1,
        probe_errors=("division by zero",),
    )
    report = SqlCoverageReport(queries=(err_q,))

    with pytest.raises(AssertionError, match="probe errors"):
        assert_sql_cov(report)
    assert_sql_cov(report, allow_probe_errors=True)

    with pytest.raises(AssertionError, match="probe errors"):
        report.assert_min_coverage(100.0)
    report.assert_min_coverage(100.0, allow_probe_errors=True)

    with sql_coverage(capture_probe_sql=True, root=tmp_path) as cov:
        assert cov._capture_probe_sql is True
        assert cov._root == str(tmp_path.resolve())


def test_sugar_provenance_and_sti_inspection() -> None:
    from dataclasses import dataclass

    from tests.test_support.dorm import CleaningTask, FrontDeskNote, Room

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RoomRow:
        number: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormWithRooms:
        code: str
        room: list[_RoomRow]

    # 1. Select.include() emits INCLUDE_CHILDREN instead of raw lateral join noise.
    cov_inc = pg.inspect_coverage(pg.select(Dormitory).include(Room).into(_DormWithRooms))
    assert {b.kind for b in cov_inc.branches} == {SqlBranchKind.INCLUDE_CHILDREN}

    # 2. seek_after emits SEEK_CURSOR instead of compound tuple comparison explosion.
    cov_seek = pg.inspect_coverage(
        pg.select(Guest).order_by(Guest.guest_id.asc()).seek_after(10).limit(5)
    )
    assert {b.kind for b in cov_seek.branches} == {SqlBranchKind.SEEK_CURSOR}

    # 3. semi_join / anti_join strip internal auto-FK correlation noise.
    cov_semi = pg.inspect_coverage(pg.select(Dormitory).semi_join(Room))
    assert {b.kind for b in cov_semi.branches} == {SqlBranchKind.WHERE_PREDICATE}
    assert len(cov_semi.branches) == 2

    # 4. asof_join / knn_join emit concise join_match outcomes.
    cov_asof = pg.inspect_coverage(
        pg.select(Booking)
        .asof_join(
            DoorEvent,
            on_at=(Booking.created_at, DoorEvent.scanned_at),
            by=(Booking.dormitory_id, DoorEvent.dormitory_id),
        )
        .allow_seq_scan(reason="unit inspection")
    )
    assert {b.kind for b in cov_asof.branches} == {SqlBranchKind.JOIN_MATCH}
    cov_knn = pg.inspect_coverage(
        pg.select(Booking)
        .knn_join(
            DoorEvent,
            on_at=(Booking.created_at, DoorEvent.scanned_at),
            by=(Booking.dormitory_id, DoorEvent.dormitory_id),
            k=2,
        )
        .allow_seq_scan(reason="unit inspection")
    )
    assert {b.kind for b in cov_knn.branches} == {SqlBranchKind.JOIN_MATCH}

    # 5. STI CleaningTask inspection includes discriminator predicate branches.
    cov_sti = pg.inspect_coverage(
        pg.select(CleaningTask).where(CleaningTask.done.is_false()).tag("sti.cleaning")
    )
    assert cov_sti.is_probeable is True
    assert cov_sti.total_count >= 2
    assert FrontDeskNote.__pg_optimistic_lock__ is True


def test_inspect_coverage_dynamic_safe_functions() -> None:
    stmt = pg.select(Guest).where(pg.func("similarity", Guest.first_name, "jumbo") > 0.3)
    cov_default = pg.inspect_coverage(stmt)
    assert cov_default.is_probeable is False
    assert cov_default.unprobeable_reason == "volatile_function:similarity"

    cov_safe = pg.inspect_coverage(stmt, safe_functions=("similarity",))
    assert cov_safe.is_probeable is True
    assert cov_safe.total_count == 3

    # Deceptive-stable built-ins remain hard-blocked even if listed in safe_functions.
    cov_deceptive = pg.inspect_coverage(
        pg.select(Guest).where(pg.func("pg_current_xact_id_if_assigned").is_not_null()),
        safe_functions=("pg_current_xact_id_if_assigned",),
    )
    assert cov_deceptive.is_probeable is False
    assert cov_deceptive.unprobeable_reason == "volatile_function:pg_current_xact_id_if_assigned"


def test_greatest_least_default_and_strict_profile_inspection() -> None:
    from tests.test_support.dorm import Room

    # GREATEST / LEAST are extracted by default (strict=False).
    q_gl = pg.select(Guest).columns(
        pg.greatest(Guest.peanut_points, pg.lit(10)).alias("hi"),
        pg.least(Guest.peanut_points, pg.lit(50)).alias("lo"),
    )
    cov_gl = pg.inspect_coverage(q_gl)
    assert cov_gl.is_probeable is True
    assert SqlBranchKind.GREATEST_LEAST_ARG in {b.kind for b in cov_gl.branches}

    # INNER JOIN, LIMIT, DISTINCT, and = ANY($1) expand only under strict=True.
    q_inner = pg.select(Dormitory).join(Room)
    assert pg.inspect_coverage(q_inner).total_count == 0
    assert SqlBranchKind.JOIN_MATCH in {
        b.kind for b in pg.inspect_coverage(q_inner, strict=True).branches
    }

    q_lim = pg.select(Guest).order_by(Guest.guest_id.asc()).limit(2)
    assert pg.inspect_coverage(q_lim).total_count == 0
    assert SqlBranchKind.LIMIT_OFFSET in {
        b.kind for b in pg.inspect_coverage(q_lim, strict=True).branches
    }

    q_dist = pg.select(Guest).columns(Guest.country).distinct()
    assert pg.inspect_coverage(q_dist).total_count == 0
    assert SqlBranchKind.DISTINCT_OUTCOME in {
        b.kind for b in pg.inspect_coverage(q_dist, strict=True).branches
    }

    q_any = pg.select(Guest).where(Guest.country.in_any(["KE", "PT"]))
    assert SqlBranchKind.ARRAY_PRED_OUTCOME not in {
        b.kind for b in pg.inspect_coverage(q_any).branches
    }
    assert SqlBranchKind.ARRAY_PRED_OUTCOME in {
        b.kind for b in pg.inspect_coverage(q_any, strict=True).branches
    }


def test_prepared_query_weak_registry_unexecuted_injection_and_xdist_dedup(
    tmp_path: Path,
) -> None:
    import gc
    import sys

    # 1. WeakSet registration & GC cleanup.
    ephemeral = prepare(lambda c: pg.select(Guest).where(Guest.country == c).tag("prep.ephemeral"))
    assert ephemeral in registered_prepared_queries()
    del ephemeral
    gc.collect()
    assert all(
        q._template(search_path=None).op_tag != "prep.ephemeral"
        for q in registered_prepared_queries()
    )

    # 2. Unexecuted PreparedQuery injected when include_unexecuted_prepared=True & matching sources.
    dead_q = prepare(lambda pts: pg.select(Guest).where(Guest.peanut_points > pts).tag("prep.dead"))
    this_file = str(Path(__file__).resolve())
    with sql_coverage(sources=(this_file,), include_unexecuted_prepared=True) as cov_dead:
        pass
    rep_dead = cov_dead.report()
    dead_entries = [q for q in rep_dead.queries if q.op_tag == "prep.dead"]
    assert len(dead_entries) == 1
    assert dead_entries[0].executions == 0
    assert dead_entries[0].covered_count == 0
    assert dead_entries[0].total_count == 2
    assert dead_entries[0].param_names == ("pts",)

    # Default include_unexecuted_prepared=False does not inject unexecuted PreparedQueries.
    with sql_coverage(sources=(this_file,)) as cov_off:
        pass
    assert all(q.op_tag != "prep.dead" for q in cov_off.report().queries)

    # 3. Xdist merge drops 0-exec duplicate with different shape_hash by (def_callsite, params).
    def_cs = SqlCallsite(file="app/queries.py", line=15, function="<module>", is_definition=True)
    b0 = _make_branch(0, outcome="true")
    b1 = _make_branch(1, outcome="false")
    w0_unexec = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="aaaaaaaaaaaaaaaa",
                sql="SELECT * FROM guest WHERE peanut_points > $1",
                op_tag="prep.xdist",
                callsites=(def_cs,),
                branches=(b0, b1),
                hit_mask=0,
                hit_counts=(0, 0),
                executions=0,
                param_names=("pts",),
            ),
        )
    )
    w1_exec = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="bbbbbbbbbbbbbbbb",
                sql='SELECT * FROM "t_1234567890ab".guest WHERE peanut_points > $1',
                op_tag="prep.xdist",
                callsites=(def_cs,),
                branches=(b0, b1),
                hit_mask=0b11,
                hit_counts=(2, 1),
                executions=3,
                param_names=("pts",),
            ),
        )
    )
    merged = SqlCoverageReport.from_json(w0_unexec.to_json()).merge(
        SqlCoverageReport.from_json(w1_exec.to_json())
    )
    assert len(merged.queries) == 1
    assert merged.queries[0].shape_hash == "bbbbbbbbbbbbbbbb"
    assert merged.queries[0].executions == 3
    assert merged.coverage_pct == pytest.approx(100.0)

    # Prepared entry without a definition callsite is kept without collapsing.
    no_def = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="cccccccccccccccc",
                sql="SELECT * FROM guest WHERE peanut_points > $1",
                callsites=(),
                branches=(b0, b1),
                hit_mask=0,
                hit_counts=(0, 0),
                executions=0,
                param_names=("pts",),
            ),
        )
    )
    assert len(merged.merge(no_def).queries) == 2

    # Exercise semi_join(where=...) and subquery-carrying default filter tagging.
    semi_where = pg.select(Guest).semi_join(Booking, where=Booking.reference_code != "")
    semi_cov = pg.inspect_coverage(semi_where)
    assert any(b.kind is SqlBranchKind.WHERE_PREDICATE for b in semi_cov.branches)
    cs_mod = importlib.import_module("pgdorm.query._compile_select")
    sub_expr = pg.exists(pg.select(Guest))
    tagged_sub = cs_mod._tag_expr(sub_expr, "default_filter", "guest")
    assert isinstance(tagged_sub, cs_mod._SubqueryCarrierExpr)
    assert tagged_sub._recompile(None) is not None

    # 4. discover_queries() discovers module-level PreparedQuery, Executable, & zero-arg builders.
    pkg_dir = tmp_path / "sample_qpkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "queries.py").write_text(
        """
import pgdorm as pg
from pgdorm.typing import Select
from tests.test_support.dorm import Guest

Q_PREP = pg.prepare(lambda c: pg.select(Guest).where(Guest.country == c).tag("disc.prep"))
Q_STMT = pg.select(Guest).where(Guest.peanut_points > 0).tag("disc.stmt")

def build_vip() -> Select[Guest]:
    return pg.select(Guest).where(Guest.peanut_points >= 100).tag("disc.builder")

def needs_arg(x: int) -> Select[Guest]:
    return pg.select(Guest).where(Guest.peanut_points > x)

def non_query() -> int:
    return 42
""",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        discovered = discover_queries("sample_qpkg")
        assert len(discovered) == 3
        with pytest.raises(TypeError, match="module or dotted module name"):
            discover_queries(123)  # ty: ignore[invalid-argument-type]
    finally:
        sys.path.remove(str(tmp_path))
        for mod_name in list(sys.modules):
            if mod_name == "sample_qpkg" or mod_name.startswith("sample_qpkg."):
                sys.modules.pop(mod_name, None)
    del dead_q


def test_coverage_helper_edge_cases_and_discover_fallbacks(tmp_path: Path) -> None:
    import asyncio
    import sys
    from types import SimpleNamespace
    from typing import Any, cast

    import _variants as variants_mod
    import extensions_and_jsonb as ext_mod
    from tests.test_support.model_fixtures import RangeOnlyBooking

    cov_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov")
    cat_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov_catalog")
    sch_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov_schema")
    rls_mod: Any = importlib.import_module("pgdorm.testing._rls_cov")
    from pgdorm.testing import discover_queries

    # 1. _sql_cov helper edges: _table_def_callsite, _rollup_table_from_key,
    #    _normalize_rollup_specs, _fold_rollup_hits, _collect_unexecuted_prepared dedup,
    #    _record_saturated_exec missing entry, _record_rollup_groups empty, finish_probe.
    loc_cls = type("LocTbl", (), {"__pg_source_location__": ("src/t.py", 7, "LocTbl")})
    loc_cs = cov_mod._table_def_callsite(loc_cls)
    assert loc_cs is not None
    assert loc_cs.line == 7
    dyn_cls = type("DynTbl", (), {})
    assert cov_mod._table_def_callsite(dyn_cls) is None
    assert cov_mod._rollup_table_from_key("nocolon", {}) is None

    fake_specs = [
        SimpleNamespace(
            index=0,
            kind="where_clause",
            outcome="kept",
            sql_fragment="x = 1",
            description="wc",
            decision_id=0,
        ),
        SimpleNamespace(
            index=1,
            kind="join_predicate",
            outcome="true",
            sql_fragment="t.k = 1",
            description="jp",
            decision_id=1,
        ),
    ]
    norm_br, kept = cov_mod._normalize_rollup_specs(fake_specs, is_table_filter=True)
    assert len(norm_br) == 1
    assert norm_br[0].kind is SqlBranchKind.WHERE_PREDICATE
    assert kept == [1]

    assert cov_mod._fold_rollup_hits(None, [0], 2) is None
    assert cov_mod._fold_rollup_hits([True], [0], 0) is None
    assert cov_mod._fold_rollup_hits([False, True], [0, 1], 2) == [False, True]

    dup_a = prepare(lambda n: pg.select(Guest).where(Guest.peanut_points > n).tag("dup.prep"))
    dup_b = prepare(lambda n: pg.select(Guest).where(Guest.peanut_points > n).tag("dup.prep"))
    this_file = str(Path(__file__).resolve())
    with sql_coverage(sources=(this_file,), include_unexecuted_prepared=True) as cov_dup:
        pass
    assert sum(1 for q in cov_dup.report().queries if q.op_tag == "dup.prep") == 1
    with sql_coverage(
        sources=(str(tmp_path / "other.py"),), include_unexecuted_prepared=True
    ) as cov_miss:
        pass
    assert cov_miss.report().queries == ()
    del dup_a, dup_b

    with SqlCoverageRecorder.pause():
        assert cov_mod._active_recorders() == ()

    rec = SqlCoverageRecorder()
    sat_main = cov_mod._MutableQueryEntry(
        cov_mod._EntryMeta(
            shape_hash="sat_main_00000001",
            sql="SELECT 1",
            op_tag=None,
            branches=(),
            unprobeable_reason=None,
        )
    )
    sat_main.executions = 1
    sat_main.rollup_hashes.append("missing_rollup_01")
    rec._entries["sat_main_00000001"] = sat_main
    assert rec._is_saturated("sat_main_00000001") is False
    rec.reset()
    pending = cov_mod._PendingProbe(
        probe=None,
        shape_hash="deadbeef00000001",
        sql="SELECT 1",
        op_tag=None,
        targets=((rec, ()),),
        unprobeable_ack_reason=None,
    )
    rec._record_saturated_exec(pending, ())
    rec._record_rollup_groups(
        pending,
        cast(Any, {"table_filter:missing:only_wc": [fake_specs[0]]}),
        (),
        [True],
    )
    assert rec.report().queries == ()
    cov_mod.finish_probe_if_completed(pending)

    # 2. _sql_cov_catalog edges: aggregate/window/mixed overloads, cache clear, error & bad rows.
    safe_funcs, _ = cat_mod.classify_safe_functions(
        [
            ("public", "agg_fn", "i", False, "a"),
            ("public", "win_fn", "s", False, "w"),
            ("public", "clash_fn", "i", False, "f"),
            ("public", "clash_fn", "i", False, "a"),
        ],
        search_path="public",
    )
    safe_map = dict(safe_funcs)
    assert safe_map["public.agg_fn"] == "aggregate"
    assert safe_map["public.win_fn"] == "window"
    assert "public.clash_fn" not in safe_map
    cat_mod.clear_safe_function_cache()

    compiled_unknown = pg.query.compile_statement(
        pg.select(Guest).where(pg.func("custom_scalar_fn", Guest.peanut_points) > 0)
    )

    class _ErrRust:
        pool_id = 999_001

        async def execute_compiled_silent(self, _q: object) -> tuple[list[object], int]:
            raise RuntimeError("catalog unavailable")

    class _MixedRowsRust:
        pool_id = 999_002

        async def execute_compiled_silent(self, _q: object) -> tuple[list[object], int]:
            return [("public", "custom_scalar_fn", "i", False, "f"), "malformed"], 0

    recorded: list[str] = []

    def _rec_cb(_tbl: object, rkey: str, _br: object, _hits: object) -> None:
        recorded.append(rkey)

    async def _run_async_checks() -> None:
        assert (
            await cat_mod.ensure_safe_functions(_ErrRust(), compiled_unknown, search_path=None)
            == ()
        )
        loaded = await cat_mod.ensure_safe_functions(
            _MixedRowsRust(), compiled_unknown, search_path=None
        )
        assert ("public.custom_scalar_fn", "scalar") in loaded
        # LRU eviction bounds _POOL_SAFE_FUNCS at _MAX_CACHED_POOLS.
        for idx in range(cat_mod._MAX_CACHED_POOLS + 2):

            class _TempRust:
                pool_id = 1_000_000 + idx

                async def execute_compiled_silent(self, _q: object) -> tuple[list[object], int]:
                    return [("public", "custom_scalar_fn", "i", False, "f")], 0

            await cat_mod.ensure_safe_functions(_TempRust(), compiled_unknown, search_path=None)
        assert len(cat_mod._POOL_SAFE_FUNCS) == cat_mod._MAX_CACHED_POOLS
        # Re-hitting an existing entry moves it to the MRU position.
        first_key = next(iter(cat_mod._POOL_SAFE_FUNCS))

        class _HitRust:
            pool_id = first_key[0]

            async def execute_compiled_silent(self, _q: object) -> tuple[list[object], int]:
                raise AssertionError("expected cache hit")

        await cat_mod.ensure_safe_functions(_HitRust(), compiled_unknown, search_path=first_key[1])
        assert next(reversed(cat_mod._POOL_SAFE_FUNCS)) == first_key
        cat_mod.clear_safe_function_cache()
        assert await sch_mod._exec_silent_rows(_ErrRust(), compiled_unknown) is None
        await sch_mod._probe_exclude_predicates(
            _ErrRust(), RangeOnlyBooking, search_path=None, record_rollup=_rec_cb
        )
        await sch_mod._probe_exclude_predicates(
            _ErrRust(), ext_mod.CabanaHold, search_path=None, record_rollup=_rec_cb
        )
        await sch_mod._probe_generated_columns(
            _ErrRust(), variants_mod.Step2.Room, search_path=None, record_rollup=_rec_cb
        )

    asyncio.run(_run_async_checks())

    # 3. _sql_cov_schema edges: unenforced check, non-partial exclude, mismatched exclusion,
    #    and non-writing policy outcomes.
    fake_tbl = SimpleNamespace(
        __pg_schema__="public",
        __pg_table__="fake",
        __pg_resolved_checks__=(
            SimpleNamespace(enforced=False, expr=None, name="ck", expr_sql="x"),
        ),
        __pg_resolved_excludes__=(
            SimpleNamespace(where_expr=None, where_sql=None, name="ex_full"),
            SimpleNamespace(where_expr=Guest.peanut_points > 0, where_sql="x > 0", name="ex_part"),
        ),
        __pg_resolved_policies__=(
            SimpleNamespace(
                name="pol_ins",
                cmd=pg.enums.PolicyCmd.INSERT,
                roles=("app",),
                with_check_expr=Guest.peanut_points > 0,
                with_check_sql="x > 0",
            ),
        ),
    )
    sch_mod._record_check_outcomes(
        fake_tbl, "fake", wrote_rows=True, exc=None, record_rollup=_rec_cb
    )
    sch_mod._record_exclude_violation(
        fake_tbl, "fake", SimpleNamespace(constraint="other_ex"), _rec_cb
    )
    sch_mod._record_policy_with_check(
        fake_tbl,
        "fake",
        dml_verb="INSERT",
        active_role="app",
        wrote_rows=False,
        exc=None,
        record_rollup=_rec_cb,
    )
    assert recorded == []

    # 4. _discover.py edges: plain non-package module, unannotated fn, default arg,
    #    bad __annotate__, bad __signature__, and builder returning None.
    mod_file = tmp_path / "single_query_mod.py"
    mod_file.write_text(
        """
import pgdorm as pg
from pgdorm.typing import Select
from tests.test_support.dorm import Guest

def unannotated():
    return pg.select(Guest)

def with_default(limit: int = 5) -> Select[Guest]:
    return pg.select(Guest).limit(limit).tag("disc.default")

def returns_none() -> Select[Guest]:
    return None

def bad_annotate() -> Select[Guest]:
    return pg.select(Guest)

def _boom(_fmt: int) -> dict[str, object]:
    raise NameError("broken")

bad_annotate.__annotate__ = _boom

def bad_sig() -> Select[Guest]:
    return pg.select(Guest)

bad_sig.__signature__ = "not-a-signature"
""",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        plain_found = discover_queries("single_query_mod")
        assert len(plain_found) == 1
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("single_query_mod", None)

    # 5. _rls_cov.py edges: schema-less table key + dynamic table callsite fallback.
    assert rls_mod._table_key(StageGuestFeed) == "stage_guest_feed"
    assert rls_mod._table_callsite(dyn_cls) == ()

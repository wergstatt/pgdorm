from pathlib import Path

import pytest

import pgdorm as pg
from pgdorm.enums import SqlBranchKind
from pgdorm.query import (
    extract_coverage_cols,
    extract_not_null_cols,
    lateral,
    lateral_jsonb,
    prepare,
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
    Bath,
    Booking,
    CleaningTask,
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
        "qualify_clause",
        "qualify_predicate",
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
    }
    assert {m.value for m in SqlBranchKind} == expected
    assert len(SqlBranchKind) == 19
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
    merged.assert_min_coverage(80.0)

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
        lambda r: pg.select(Region).join_cte(r, Region.region_id, r.col("region_id")),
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

    # LateralJsonb
    lj = lateral_jsonb(
        Dormitory,
        Room,
        on=(Dormitory.dormitory_id, Room.dormitory_id),
        fields=(Room.room_id,),
        alias="rooms",
    )
    lj_map = dict(extract_not_null_cols(lj))
    assert {"_p", "_c", "dormitory", "room"} <= set(lj_map)

    # DML statements: Insert, InsertMany, InsertSubtype, InsertFromSelect, Update, Delete, Merge
    ins = pg.insert(Region).values(Region(code="eu", name="Europe")).returning(Region)
    assert "region" in dict(extract_not_null_cols(ins))

    ins_many = pg.insert_many(Region, [Region(code="eu", name="Europe")])
    assert "region" in dict(extract_not_null_cols(ins_many))

    ins_sub = pg.insert_subtype(CleaningTask, task_id=1, extra_towels=3)
    assert "cleaning_task" in dict(extract_not_null_cols(ins_sub))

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

    del_wcte = pg.delete(Task).using(wcte).where(Task.room_id == wcte.col("room_id"))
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
    # _not_null_for_tables and _range_cols_for_tables with schema-qualified and schema-less tables
    nn_map = dict(sql_cov_mod._not_null_for_tables((Region, StageGuestFeed)))
    assert "region" in nn_map
    assert "stage_guest_feed" in nn_map
    rng_map = dict(sql_cov_mod._range_cols_for_tables((Booking, StageGuestFeed)))
    assert rng_map["booking"] == ("stay",)
    assert rng_map["desk.booking"] == ("stay",)
    assert rng_map["stage_guest_feed"] == ()

    # _MutableQueryEntry op_tag backfill and probe_error recording
    entry = sql_cov_mod._MutableQueryEntry(
        shape_hash="0123456789abcdef",
        sql="SELECT 1",
        op_tag=None,
        branches=(),
        unprobeable_reason=None,
    )
    entry.record(op_tag="late.tag", callsites=(), hits=None, probe_error="probe boom")
    frozen = entry.freeze(root_path=Path.cwd())
    assert frozen.op_tag == "late.tag"
    assert frozen.probe_errors == ("probe boom",)

    # capture_probe_sql=True + explicit root + strict schema-qualified _collect_safe_funcs()
    from pgdorm.routine import registered_functions

    @pg.function(schema="desk", volatility=pg.enums.Volatility.IMMUTABLE)
    def _cov_safe_probe_udf(x: pg.Arg[int]) -> int:
        return x + 1  # ty: ignore[invalid-explicit-return]

    @_cov_safe_probe_udf.overload()
    def _cov_safe_probe_udf_str(x: pg.Arg[str]) -> str:
        return x  # ty: ignore[invalid-explicit-return]

    @pg.function(schema="desk", volatility=pg.enums.Volatility.VOLATILE)
    def _cov_vol_probe_udf(x: pg.Arg[int]) -> int:
        return x + 1  # ty: ignore[invalid-explicit-return]

    try:
        assert _cov_safe_probe_udf(Guest.guest_id)._pg_type == "int8"
        rec_probe = SqlCoverageRecorder(capture_probe_sql=True, root=Path.cwd())
        assert rec_probe._capture_probe_sql is True
        safe_funcs = sql_cov_mod._collect_safe_funcs()
        safe_by_name = {sf.name: sf for sf in safe_funcs}
        assert "desk._cov_safe_probe_udf" in safe_by_name
        assert "_cov_safe_probe_udf" not in safe_by_name
        assert "desk._cov_vol_probe_udf" not in safe_by_name
        assert all("." in sf.name for sf in safe_funcs)
        assert safe_by_name["desk._cov_safe_probe_udf"].volatility is pg.enums.Volatility.IMMUTABLE
        assert safe_by_name["desk._cov_safe_probe_udf"].strict is False
        assert safe_by_name["desk._cov_safe_probe_udf"].returns_nullable is False
    finally:
        registered_functions().pop("desk._cov_safe_probe_udf", None)
        registered_functions().pop("desk._cov_vol_probe_udf", None)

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


def test_volatility_stable_and_immutable_guardrails() -> None:
    from pgdorm.enums import Volatility
    from pgdorm.routine import registered_functions

    @pg.function(schema="desk", volatility=Volatility.VOLATILE)
    def _cov_bump_seq(x: pg.Arg[int]) -> int:
        return x + 1  # ty: ignore[invalid-explicit-return]

    @pg.function(schema="desk", volatility=Volatility.IMMUTABLE)
    def _cov_pure_helper(x: pg.Arg[int]) -> int:
        return x + 1  # ty: ignore[invalid-explicit-return]

    try:
        # STABLE rejects VOLATILE callees and volatile SQL markers unless override is set
        with pytest.raises(pg.SchemaLintError, match=r"STABLE function .* calls volatile function"):

            @pg.function(schema="desk", volatility=Volatility.STABLE)
            def _bad_stable_callee(x: pg.Arg[int]) -> int:
                return _cov_bump_seq(x)  # ty: ignore[invalid-explicit-return]

        with pytest.raises(pg.SchemaLintError, match=r"STABLE function .* invokes volatile SQL"):

            @pg.function(schema="desk", volatility=Volatility.STABLE)
            def _bad_stable_rand(x: pg.Arg[int]) -> float:
                return pg.func("random", returns=float)  # ty: ignore[invalid-explicit-return]

        # STABLE allows IMMUTABLE callees, table reads, now(), and explicit volatility_override
        @pg.function(schema="desk", volatility=Volatility.STABLE)
        def _ok_stable(x: pg.Arg[int]) -> int:
            return _cov_pure_helper(x)  # ty: ignore[invalid-explicit-return]

        @pg.function(
            schema="desk",
            volatility=Volatility.STABLE,
            volatility_override="seeded deterministic rng",
        )
        def _override_stable(x: pg.Arg[int]) -> int:
            return _cov_bump_seq(x)  # ty: ignore[invalid-explicit-return]

        # IMMUTABLE rejects bare SQLValueFunction tokens (current_date, current_user)
        from datetime import date

        with pytest.raises(
            pg.SchemaLintError, match="invokes non-immutable SQL function 'current_date'"
        ):

            @pg.function(schema="desk", volatility=Volatility.IMMUTABLE)
            def _bad_imm_date(x: pg.Arg[int]) -> date:
                return pg.func("current_date", returns=date)  # ty: ignore[invalid-explicit-return]

        # Column/identifier containing current_date_str does not false-positive
        @pg.function(schema="desk", volatility=Volatility.IMMUTABLE)
        def _ok_imm_col(current_date_str: pg.Arg[str]) -> str:
            return current_date_str  # ty: ignore[invalid-explicit-return]
    finally:
        for fn_name in (
            "desk._cov_bump_seq",
            "desk._cov_pure_helper",
            "desk._ok_stable",
            "desk._override_stable",
            "desk._ok_imm_col",
        ):
            registered_functions().pop(fn_name, None)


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
    empty_xml = ET.fromstring(empty.to_cobertura().split("\n", 2)[2])  # noqa: S314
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
    cob_root = ET.fromstring(cob_text.split("\n", 2)[2])  # noqa: S314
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
    from datetime import date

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

    # Verifiable UPDATE, MERGE, SetOp, WithQuery, LateralJsonb, Returning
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
        pg.with_(read_cte, query=pg.select(read_cte).columns(read_cte.col("region_id")))
    )
    assert cov_with.is_probeable is True

    lat = lateral_jsonb(
        Dormitory,
        Room,
        on=(Dormitory.dormitory_id, Room.dormitory_id),
        fields=[Room.number],
        alias="rooms",
    ).where(Dormitory.code == "LIS")
    assert pg.inspect_coverage(lat).is_probeable is True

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
        pg.with_(wcte, query=pg.select(wcte).columns(wcte.col("guest_id"))).allow_unprobeable(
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

    cov_cti = pg.inspect_coverage(
        pg.insert(MudBath)
        .values(
            MudBath(
                room_id=1,
                installed_on=date(2026, 1, 1),
                capacity_liters=500,
                mud_temp_c=38,
            )
        )
        .allow_unprobeable(reason="multi-table CTI insert")
    )
    assert cov_cti.is_probeable is False
    assert cov_cti.unprobeable_reason == "no_ast"
    assert cov_cti.unprobeable_ack_reason == "multi-table CTI insert"


def test_allow_unprobeable_all_builders_wrappers_and_validation() -> None:
    from dataclasses import dataclass
    from datetime import date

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
        lateral_jsonb(
            Dormitory,
            Room,
            on=(Dormitory.dormitory_id, Room.dormitory_id),
            fields=[Room.number],
            alias="rooms",
        ).allow_unprobeable(reason="lat"),
        pg.insert(Region).values(sample_region).allow_unprobeable(reason="ins"),
        pg.insert_many(Region, [sample_region]).allow_unprobeable(reason="insm"),
        pg.insert(Region)
        .allow_unprobeable(reason="ins_from_sel")
        .from_select(
            pg.select(Region).columns(Region.code, Region.name), [Region.code, Region.name]
        ),
        pg.insert_subtype(Bath, room_fixture_id=1, capacity_liters=300).allow_unprobeable(
            reason="sub"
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
        .values(
            MudBath(
                room_id=1,
                installed_on=date(2026, 1, 1),
                capacity_liters=500,
                mud_temp_c=38,
            )
        )
        .returning(MudBath.room_fixture_id)
        .allow_unprobeable(reason="cti_ret"),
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
        shape_hash="m000000000000001",
        sql="SELECT uuidv7()",
        op_tag=None,
        branches=(),
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason="beta",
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


def test_user_func_spec_nullability_and_builtins_consolidation() -> None:
    import importlib

    from pgdorm.enums import Volatility
    from pgdorm.routine import registered_functions

    is_volatile_default = importlib.import_module(
        "pgdorm.migrate._plan._op_base"
    ).is_volatile_default
    check_volatility_guardrail = importlib.import_module(
        "pgdorm.routine._function"
    ).check_volatility_guardrail

    # 1. Session-mutating built-ins delegated to Rust FFI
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

    # 2. Volatile default detection delegated to Rust FFI
    assert is_volatile_default(None) is False
    assert is_volatile_default("uuidv4()") is True
    assert is_volatile_default("random_normal()") is True
    assert is_volatile_default("array_shuffle(ARRAY[1,2])") is True
    assert is_volatile_default("public.uuid_generate_v4()") is True
    assert is_volatile_default("'random()'") is False
    assert is_volatile_default("0::numeric(10,2)") is False
    assert is_volatile_default("now()") is False
    assert is_volatile_default("coalesce(NULL, 'x')") is False

    # 3. @pg.function volatility guardrail + UserFuncSpec strict vs nullable nullability pruning
    @pg.function(schema="desk", volatility=Volatility.IMMUTABLE, strict=True)
    def _cov_len_norm(v: pg.Arg[str]) -> int:
        # MixedImmutableStable built-in `length` is permitted in IMMUTABLE functions
        return pg.func("length", v, returns=int)  # ty: ignore[invalid-explicit-return]

    @pg.function(schema="desk", volatility=Volatility.IMMUTABLE, strict=True)
    def _cov_nullable_ret(v: pg.Arg[str]) -> str | None:
        return pg.func("nullif", v, pg.lit(""), returns=str)  # ty: ignore[invalid-explicit-return]

    @pg.function(schema="desk", volatility=Volatility.STABLE)
    def _cov_stable_setting(key: pg.Arg[str]) -> str | None:
        return pg.func("current_setting", key, True, returns=str)  # ty: ignore[invalid-explicit-return]

    @pg.function(schema="desk", volatility=Volatility.VOLATILE)
    def _cov_volatile_udf(v: pg.Arg[str]) -> str:
        return v  # ty: ignore[invalid-explicit-return]

    try:
        assert is_volatile_default("desk._cov_len_norm('a')") is False
        assert is_volatile_default("desk._cov_stable_setting('app.tenant')") is False
        assert is_volatile_default("desk._cov_volatile_udf('a')") is True

        # Pure STABLE built-ins (`now`, `current_setting`) and bare `CURRENT_DATE` rejected
        with pytest.raises(pg.SchemaLintError, match="invokes non-immutable SQL function 'now'"):

            @pg.function(schema="desk", volatility=Volatility.IMMUTABLE)
            def _bad_imm_now(v: pg.Arg[str]) -> str:
                _ = v
                return pg.func("now", returns=str)  # ty: ignore[invalid-explicit-return]

        with pytest.raises(
            pg.SchemaLintError, match="invokes non-immutable SQL function 'current_date'"
        ):
            check_volatility_guardrail(
                qualified_name="desk._bad_imm_bare_date",
                volatility=Volatility.IMMUTABLE,
                volatility_override=None,
                reads_table=False,
                referenced_fns=("current_date",),
                called_fns=[],
            )

        # Strict non-nullable UDF on NOT NULL column prunes `unknown` branch
        cov_strict = pg.inspect_coverage(pg.select(Guest).where(_cov_len_norm(Guest.email) > 3))
        assert cov_strict.is_probeable is True
        strict_outcomes = {
            b.outcome for b in cov_strict.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
        }
        assert "unknown" not in strict_outcomes

        # Nullable-return UDF on NOT NULL column preserves `unknown` branch
        cov_nullable = pg.inspect_coverage(
            pg.select(Guest).where(_cov_nullable_ret(Guest.email) == "a@b.com")
        )
        assert cov_nullable.is_probeable is True
        nullable_outcomes = {
            b.outcome for b in cov_nullable.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
        }
        assert "unknown" in nullable_outcomes
    finally:
        for key in (
            "desk._cov_len_norm",
            "desk._cov_nullable_ret",
            "desk._cov_stable_setting",
            "desk._cov_volatile_udf",
        ):
            registered_functions().pop(key, None)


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


def test_not_null_extraction_for_cti_dml_aliased_sources_and_projection_subqueries() -> None:
    import importlib

    from tests.test_support.dorm import RoomFixture

    get_pk_template = importlib.import_module("pgdorm.runtime._executors").get_pk_template

    # 1. CTI UPDATE and DELETE include ancestor NOT NULL columns (no spurious unknown on PK joins).
    upd_cti = pg.update(MudBath).set(mud_temp_c=40).where(RoomFixture.room_id == 1)
    del_cti = pg.delete(MudBath).where(RoomFixture.room_id == 1)
    for stmt in (upd_cti, del_cti):
        nn_tables = {tbl for tbl, _ in extract_not_null_cols(stmt)}
        assert {"mud_bath", "bath", "room_fixture"}.issubset(nn_tables)
        cov = pg.inspect_coverage(stmt)
        assert cov.is_probeable is True
        assert all(b.outcome != "unknown" for b in cov.branches)

    # 2. Update.from_(Table.alias) and Delete.using(Table.alias) include aliased NOT NULL columns.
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
    scalar_expr = pg.scalar(sub_cnt).alias("room_cnt")
    carrier_expr = (pg.scalar(sub_cnt) + 1).alias("room_cnt_plus")
    sel_sub = pg.select(Dormitory).columns(Dormitory.code, scalar_expr, carrier_expr)
    nn_sub = {tbl for tbl, _ in extract_not_null_cols(sel_sub)}
    assert {"dormitory", "room"}.issubset(nn_sub)
    cov_sub = pg.inspect_coverage(sel_sub)
    assert cov_sub.is_probeable is True
    assert all(b.outcome != "unknown" for b in cov_sub.branches if "room_id" in b.sql_fragment)

    # Scalar subquery inside projection referencing a read CTE still hoists the CTE cleanly.
    rcte = pg.cte("active_rooms", pg.select(Room).where(Room.room_id > 0))
    sub_from_cte = pg.select(rcte).columns(pg.func("count", pg.lit(1)))
    hoisted_sel = pg.select(Dormitory).columns(Dormitory.code, pg.scalar(sub_from_cte).alias("c"))
    assert "WITH active_rooms AS" in pg.compile(hoisted_sel).sql

    # 4. get_pk_template returns the compiled Select statement with CTI ancestor NOT NULL info.
    pk_col, pk_stmt, _ = get_pk_template(MudBath, None)
    assert pk_col.name == "room_fixture_id"
    assert {"mud_bath", "bath", "room_fixture"}.issubset(
        {tbl for tbl, _ in extract_not_null_cols(pk_stmt)}
    )


def test_inspect_coverage_flags_nested_unprobeable_constructs() -> None:
    q_skip = pg.select(Guest).where(Guest.guest_id == 1).for_update(skip_locked=True)
    nested_unprobeable = [
        (pg.union_all(q_skip, pg.select(Guest)), "skip_locked"),
        (pg.select(Booking).where(pg.exists(q_skip)), "skip_locked"),
        (
            pg.with_(
                c := pg.cte("locked_g", q_skip),
                query=pg.select(c).columns(c.col("guest_id")),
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
                pg.scalar(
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
        (
            pg.select(Guest).columns(Guest.guest_id).qualify(pg.func("random") > 0.5),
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


def test_range_cols_srf_session_mutators_and_schema_shadowed_udf_inspection() -> None:
    from datetime import date

    from pgdorm.enums import Volatility
    from pgdorm.routine import registered_functions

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
        pg.func("jsonb_path_exists", Guest.preferences, "strict $.missing", returns=bool),
        pg.func("jsonb_path_query_first", Guest.preferences, "$.missing").is_not_null(),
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
            pg.select(Guest).where(pg.func("jsonb_object_keys", Guest.preferences) == "x"),
            "jsonb_object_keys",
        ),
    ):
        assert pg.inspect_coverage(stmt).unprobeable_reason == f"set_returning_expr:{expected_fn}"

    # Session-state-mutating built-ins are rejected at query-build time.
    for bad_fn in ("loread", "lowrite", "setseed", "lo_open", "pg_catalog.lo_unlink"):
        with pytest.raises(pg.QueryBuildError, match="mutates session state"):
            pg.func(bad_fn, 1)

    # Schema-shadowed UDF `desk.lower` (VOLATILE) is NOT mistaken for `pg_catalog.lower`.
    @pg.function(schema="desk", volatility=Volatility.VOLATILE, strict=True)
    def lower(v: pg.Arg[str]) -> str:
        return pg.func("pg_catalog.lower", v, returns=str)  # ty: ignore[invalid-explicit-return]

    try:
        cov_shadow = pg.inspect_coverage(pg.select(Guest).where(lower(Guest.first_name) == "a"))
        assert cov_shadow.unprobeable_reason == "volatile_function:desk.lower"
        cov_pg = pg.inspect_coverage(
            pg.select(Guest).where(
                pg.func("pg_catalog.lower", Guest.first_name, returns=str) == "a"
            )
        )
        assert cov_pg.is_probeable is True
    finally:
        registered_functions().pop("desk.lower", None)

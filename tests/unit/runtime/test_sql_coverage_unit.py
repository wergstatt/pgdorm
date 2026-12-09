from pathlib import Path

import pytest

import pgdorm as pg
from pgdorm.enums import SqlBranchKind
from pgdorm.query import (
    extract_not_null_cols,
    lateral,
    lateral_jsonb,
    prepare,
    table_not_null_cols,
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
    Booking,
    CleaningTask,
    DoorEvent,
    Dormitory,
    Guest,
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
    assert "1 branchless, 1 unprobeable, 1 probe errors" in term_missing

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
    # _not_null_for_tables with schema-qualified (Region) and schema-less (StageGuestFeed) tables
    nn_map = dict(sql_cov_mod._not_null_for_tables((Region, StageGuestFeed)))
    assert "region" in nn_map
    assert "stage_guest_feed" in nn_map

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
        assert "desk._cov_safe_probe_udf" in safe_funcs
        assert "_cov_safe_probe_udf" not in safe_funcs
        assert "desk._cov_vol_probe_udf" not in safe_funcs
        assert all("." in name for name in safe_funcs)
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
    assert rep_mod._cobertura_rate(0, 0) == "1"
    assert rep_mod._cobertura_rate(2, 2) == "1"
    assert rep_mod._cobertura_rate(0, 2) == "0"
    assert rep_mod._cobertura_rate(19999, 20000) == "0.9999"
    assert rep_mod._cobertura_rate(1, 100000) == "0.0001"
    assert rep_mod._resolve_base_dir(None, str(root_dir)) == root_dir.resolve()
    assert rep_mod._resolve_base_dir(None, "/nonexistent/stale/runner/root") == Path.cwd().resolve()

    # Code Quality verification: GitLab Free schema + 32-char SHA-256 fingerprints + diagnoses
    cq_items = json.loads(ab.to_codequality(base_dir=root_dir))
    assert len(cq_items) == 9  # 6 missed in q1 + 1 missed in q2 + 2 missed in q3
    assert all(len(item["fingerprint"]) == 32 for item in cq_items)
    assert all(item["severity"] == "minor" for item in cq_items)
    descs = [item["description"] for item in cq_items]
    assert any("always true" in d for d in descs)
    assert any("always false" in d for d in descs)
    assert any("never evaluated" in d for d in descs)
    assert any("case_arm:when[1]): col_6 > 0" in d for d in descs)  # 2+ hit outcomes -> no "always"
    # 100% covered report produces []
    assert json.loads(SqlCoverageReport(queries=(q4_full,)).to_codequality(base_dir=root_dir)) == []

import importlib
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.enums import SqlBranchKind
from pgdorm.runtime import (
    SqlBranch,
    SqlCallsite,
    SqlCoverageConfig,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
)
from tests.unit.runtime._sql_cov_helpers import make_branch

pytestmark = pytest.mark.unit


def test_recorder_lifecycle_and_sources_filtering(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="SqlCoverageConfig instance"):
        SqlCoverageRecorder("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="not a bare str"):
        SqlCoverageRecorder(SqlCoverageConfig(sources="pgdorm"))
    with pytest.raises(ValueError, match="non-empty"):
        SqlCoverageRecorder(SqlCoverageConfig(sources=("   ",)))

    app_dir = tmp_path / "myapp"
    app_dir.mkdir()
    app_file = (app_dir / "orders.py").resolve()
    app_file.write_text("# app\n", encoding="utf-8")
    test_file = (tmp_path / "tests" / "test_orders.py").resolve()

    pgdorm_migrate_file = str(
        (Path(pgd.__file__).resolve().parent / "migrate" / "_catalog" / "_from_pg.py").resolve()
    )
    pgdorm_doctor_file = str(
        (Path(pgd.__file__).resolve().parent / "runtime" / "_doctor.py").resolve()
    )

    cs_app = SqlCallsite(file=str(app_file), line=12, function="list_orders")
    cs_test = SqlCallsite(file=str(test_file), line=20, function="test_list")
    cs_migrate = SqlCallsite(file=pgdorm_migrate_file, line=50, function="introspect")
    cs_doctor = SqlCallsite(file=pgdorm_doctor_file, line=147, function="doctor")

    # sources=("pgdorm",): attributes migrate + doctor, excludes tests & myapp
    rec_pgdorm = SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm",)))
    assert rec_pgdorm._match_callsites(cs_migrate, None) == (cs_migrate,)
    assert rec_pgdorm._match_callsites(cs_doctor, None) == (cs_doctor,)
    assert rec_pgdorm._match_callsites(cs_test, None) is None
    assert rec_pgdorm._match_callsites(cs_app, None) is None
    assert rec_pgdorm._match_callsites(None, None) is None

    # sources=("pgdorm.migrate",): attributes migrate only, excludes doctor
    rec_migrate = SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm.migrate",)))
    assert rec_migrate._match_callsites(cs_migrate, None) == (cs_migrate,)
    assert rec_migrate._match_callsites(cs_doctor, None) is None

    # sources=(str(app_dir),): attributes myapp/, excludes tests & pgdorm; catches hoisted def_cs
    rec_app = SqlCoverageRecorder(SqlCoverageConfig(sources=(str(app_dir), str(app_dir))))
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
    rec_all = SqlCoverageRecorder(SqlCoverageConfig(include_internal=True))
    assert rec_all._match_callsites(cs_migrate, None) == (cs_migrate,)
    assert rec_all._match_callsites(cs_doctor, None) == (cs_doctor,)

    # Unresolvable / single-module / built-in / invalid-name sources resolve cleanly
    rec_missing = SqlCoverageRecorder(
        SqlCoverageConfig(sources=("nonexistent_pkg_xyz_999", "bad..mod", "sys"))
    )
    assert rec_missing._match_callsites(cs_test, None) is None
    rec_enums = SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm.enums",)))
    enums_file = str((Path(pgd.__file__).resolve().parent / "enums.py").resolve())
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
        make_branch(0, kind=SqlBranchKind.WHERE_PREDICATE, outcome="true", decision_id=0),
        make_branch(1, kind=SqlBranchKind.WHERE_PREDICATE, outcome="false", decision_id=0),
        make_branch(2, kind=SqlBranchKind.CASE_PREDICATE, outcome="true", decision_id=1),
        make_branch(3, kind=SqlBranchKind.CASE_PREDICATE, outcome="false", decision_id=1),
        make_branch(4, kind=SqlBranchKind.CASE_PREDICATE, outcome="unknown", decision_id=1),
        make_branch(5, kind=SqlBranchKind.CASE_ARM, outcome="when[0]", decision_id=2),
        make_branch(6, kind=SqlBranchKind.CASE_ARM, outcome="when[1]", decision_id=2),
        make_branch(7, kind=SqlBranchKind.CASE_ARM, outcome="else", decision_id=2),
        make_branch(8, kind=SqlBranchKind.JOIN_PREDICATE, outcome="true", decision_id=3),
        make_branch(9, kind=SqlBranchKind.JOIN_PREDICATE, outcome="false", decision_id=3),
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
            make_branch(0, kind=SqlBranchKind.WHERE_PREDICATE, outcome="true", decision_id=0),
            make_branch(1, kind=SqlBranchKind.WHERE_PREDICATE, outcome="false", decision_id=0),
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
            make_branch(0, outcome="true", decision_id=0),
            make_branch(1, outcome="false", decision_id=0),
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
        branches=(make_branch(0, outcome="true", decision_id=0),),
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

    rep_mod = importlib.import_module("pgdorm.runtime._sql_cov._report_model")
    exp_mod = importlib.import_module("pgdorm.runtime._sql_cov._export_formats")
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

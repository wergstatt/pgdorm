import importlib
import json
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.enums import SqlBranchKind
from pgdorm.runtime import SqlCallsite, SqlCoverageConfig, SqlCoverageRecorder, SqlCoverageReport
from tests.test_support.sql_cov_helpers import make_branch, make_query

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
    pkg = Path(pgd.__file__).resolve().parent
    cs_app = SqlCallsite(file=str(app_file), line=12, function="list_orders")
    cs_test = SqlCallsite(
        file=str((tmp_path / "tests" / "test_orders.py").resolve()), line=20, function="test_list"
    )
    cs_migrate = SqlCallsite(
        file=str((pkg / "migrate/_catalog/_from_pg.py").resolve()), line=50, function="introspect"
    )
    cs_doctor = SqlCallsite(
        file=str((pkg / "runtime/_doctor.py").resolve()), line=147, function="doctor"
    )
    cs_enums = SqlCallsite(file=str((pkg / "enums.py").resolve()), line=1, function="x")

    cases = [
        (
            SqlCoverageConfig(sources=("pgdorm",)),
            [
                (cs_migrate, None, (cs_migrate,)),
                (cs_doctor, None, (cs_doctor,)),
                (cs_test, None, None),
                (cs_app, None, None),
                (None, None, None),
            ],
        ),
        (
            SqlCoverageConfig(sources=("pgdorm.migrate",)),
            [(cs_migrate, None, (cs_migrate,)), (cs_doctor, None, None)],
        ),
        (
            SqlCoverageConfig(sources=(str(app_dir), str(app_dir))),
            [
                (cs_app, None, (cs_app,)),
                (cs_test, None, None),
                (cs_migrate, None, None),
                (cs_test, cs_app, (cs_app,)),
            ],
        ),
        (
            SqlCoverageConfig(),
            [
                (cs_app, None, (cs_app,)),
                (cs_test, None, (cs_test,)),
                (cs_migrate, None, None),
                (None, None, ()),
            ],
        ),
        (
            SqlCoverageConfig(include_internal=True),
            [(cs_migrate, None, (cs_migrate,)), (cs_doctor, None, (cs_doctor,))],
        ),
        (
            SqlCoverageConfig(sources=("nonexistent_pkg_xyz_999", "bad..mod", "sys")),
            [(cs_test, None, None)],
        ),
        (SqlCoverageConfig(sources=("pgdorm.enums",)), [(cs_enums, None, (cs_enums,))]),
    ]
    for cfg, checks in cases:
        rec = SqlCoverageRecorder(cfg)
        for cs, def_cs, expected in checks:
            assert rec._match_callsites(cs, def_cs) == expected

    rec_default = SqlCoverageRecorder()
    rec_default.__exit__(None, None, None)
    with rec_default as entered:
        assert entered is rec_default
        assert rec_default.report() == SqlCoverageReport()
        rec_default.reset()

    rec_a, rec_b = SqlCoverageRecorder(), SqlCoverageRecorder()
    rec_a.install_session()
    rec_a.install_session()
    rec_b.install_session()
    rec_a.uninstall_session()
    rec_b.uninstall_session()
    rec_b.uninstall_session()


def test_deterministic_xdist_merge_and_exporters_lcov_cobertura_codequality(tmp_path: Path) -> None:
    root_dir = tmp_path / "repo"
    (root_dir / "app" / "sub").mkdir(parents=True)
    app_file = (root_dir / "app" / "sub" / "orders.py").resolve()
    app_file.write_text("# orders\n", encoding="utf-8")

    branches_q1 = (
        make_branch(0, outcome="true", decision_id=0),
        make_branch(1, outcome="false", decision_id=0),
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
    pair_br = (make_branch(0, outcome="true"), make_branch(1, outcome="false"))

    q1_a = make_query(
        "aaa1111111111111",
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
    q1_b = make_query(
        "aaa1111111111111",
        op_tag="orders.a_tag",
        callsites=(cs_def,),
        branches=branches_q1,
        hit_mask=(1 << 3) | (1 << 7),
        hit_counts=(0, 0, 0, 3, 0, 0, 0, 1, 0, 0),
        probe_sql="SELECT ARRAY[true]",
        probe_timing="read_only",
        probe_errors=("err_a",),
    )
    q2_same_line = make_query(
        "bbb2222222222222", "SELECT 2", callsites=(cs_def,), branches=pair_br, hit_mask=0b01
    )
    q3_root_unexec = make_query(
        "ccc3333333333333",
        "SELECT 3",
        callsites=(SqlCallsite(file="top.py", line=7, function="run_top"),),
        branches=(
            make_branch(0, outcome="true", sql_fragment="x < 10 & y > 0", description="x < 10"),
            make_branch(
                1, outcome="false", sql_fragment="x < 10 & y > 0", description="not (x < 10)"
            ),
        ),
        executions=0,
    )
    q4_full = make_query(
        "ddd4444444444444",
        "SELECT 4",
        callsites=(SqlCallsite(file=r"app\sub\orders.py", line=80, function="count_orders"),),
        branches=pair_br,
        hit_mask=0b11,
        hit_counts=(4, 2),
        executions=6,
    )
    q_skip_unp = make_query(
        "eee5555555555555",
        "SELECT random()",
        callsites=(cs_def,),
        unprobeable_reason="volatile_function:random",
    )
    q_skip_branchless = make_query("fff6666666666666", callsites=(cs_def,))
    q_skip_unattr = make_query("9997777777777777", branches=(make_branch(0),), hit_mask=1)

    rep_a = SqlCoverageReport(
        queries=(q1_a, q3_root_unexec, q_skip_unp, q_skip_unattr), root=str(root_dir)
    )
    rep_b = SqlCoverageReport(
        queries=(q1_b, q2_same_line, q4_full, q_skip_branchless), root=str(root_dir)
    )
    ab, ba = rep_a.merge(rep_b), rep_b.merge(rep_a)
    assert ab == ba
    for out_a, out_b in (
        (ab.to_json(), ba.to_json()),
        (ab.to_lcov(base_dir=root_dir), ba.to_lcov(base_dir=root_dir)),
        (ab.to_cobertura(base_dir=root_dir), ba.to_cobertura(base_dir=root_dir)),
        (ab.to_codequality(base_dir=root_dir), ba.to_codequality(base_dir=root_dir)),
        (ab.to_manifest(base_dir=root_dir), ba.to_manifest(base_dir=root_dir)),
        (ab.format_term(base_dir=root_dir), ba.format_term(base_dir=root_dir)),
    ):
        assert out_a == out_b
    manifest_file = tmp_path / "cov-manifest.json"
    pgdorm_targets = importlib.import_module("pgdorm.runtime._sql_cov._report_model")
    pgdorm_targets.SqlReportTargets.parse([f"manifest:{manifest_file}"]).write_files(
        ab, base_dir=root_dir
    )
    assert (
        json.loads(manifest_file.read_text(encoding="utf-8"))["format"] == "pgdorm-query-manifest"
    )

    merged_q1 = next(q for q in ab.queries if q.shape_hash == "aaa1111111111111")
    assert merged_q1.callsites[0] == cs_def
    assert merged_q1.op_tag == "orders.a_tag"
    assert merged_q1.probe_errors == ("err_a", "err_b")
    assert (merged_q1.probe_sql, merged_q1.probe_timing) == ("SELECT ARRAY[true]", "read_only")
    assert SqlCoverageReport.from_json(ab.to_json()) == ab

    no_counts_lcov = SqlCoverageReport(queries=(replace(q2_same_line, hit_counts=()),)).to_lcov(
        base_dir=root_dir
    )
    assert "BRDA:42,0,0,1" in no_counts_lcov
    assert "BRDA:42,0,1,0" in no_counts_lcov

    empty = SqlCoverageReport()
    assert empty.to_lcov() == ""
    assert json.loads(empty.to_codequality()) == []
    empty_xml = ET.fromstring(empty.to_cobertura().split("\n", 2)[2])  # noqa: S314 — parses trusted in-process Cobertura XML output
    assert (empty_xml.attrib["line-rate"], empty_xml.attrib["branch-rate"]) == ("1", "1")
    assert [s.text for s in empty_xml.findall("./sources/source")] == ["."]

    lcov_text = ab.to_lcov(base_dir=root_dir)
    for token in (
        "SF:app/sub/orders.py",
        "SF:top.py",
        "DA:42,4",
        "DA:7,0",
        "BRDA:7,0,0,-",
        "BRDA:42,4,0,1",
        "BRDA:42,4,1,0",
        "BRF:14",
        "BRH:7",
    ):
        assert token in lcov_text
    assert f"SF:{(root_dir / 'app/sub/orders.py').as_posix()}" in ab.to_lcov(
        base_dir=Path("/nonexistent-other-root")
    )
    assert "SF:a_test.py" not in lcov_text

    cob_text = ab.to_cobertura(base_dir=root_dir, timestamp=1700000000)
    assert "coverage-04.dtd" in cob_text
    cob_root = ET.fromstring(cob_text.split("\n", 2)[2])  # noqa: S314 — parses trusted in-process Cobertura XML output
    assert (
        cob_root.attrib["timestamp"],
        cob_root.attrib["branches-covered"],
        cob_root.attrib["branches-valid"],
    ) == ("1700000000", "7", "16")
    pkgs = {p.attrib["name"]: p for p in cob_root.findall("./packages/package")}
    assert set(pkgs) == {".", "app.sub"}
    orders_cls = pkgs["app.sub"].find("./classes/class")
    assert orders_cls is not None
    assert [child.tag for child in orders_cls] == ["methods", "lines"]
    line42 = orders_cls.find("./lines/line[@number='42']")
    assert line42 is not None
    assert (line42.attrib["hits"], line42.attrib["condition-coverage"]) == (
        "4",
        "41% (5/12)",
    )
    assert [
        (c.attrib["number"], c.attrib["type"], c.attrib["coverage"])
        for c in line42.findall("./conditions/condition")
    ] == [
        ("0", "jump", "50%"),
        ("1", "switch", "33%"),
        ("2", "switch", "66%"),
        ("3", "jump", "0%"),
        ("4", "jump", "50%"),
    ]

    rep_mod = importlib.import_module("pgdorm.runtime._sql_cov._report_model")
    exp_mod = importlib.import_module("pgdorm.runtime._sql_cov._export_formats")
    for cov_n, total_n, expected in (
        (0, 0, "1"),
        (2, 2, "1"),
        (0, 2, "0"),
        (19999, 20000, "0.9999"),
        (1, 100000, "0.0001"),
    ):
        assert exp_mod._cobertura_rate(cov_n, total_n) == expected
    assert rep_mod._resolve_base_dir(None, str(root_dir)) == root_dir.resolve()
    assert rep_mod._resolve_base_dir(None, "/nonexistent/stale/runner/root") == Path.cwd().resolve()

    cq_items = json.loads(ab.to_codequality(base_dir=root_dir))
    assert len(cq_items) == 10
    assert all(len(i["fingerprint"]) == 32 for i in cq_items)
    branch_items = [i for i in cq_items if i["check_name"] != "pgdorm.sql_coverage.unprobeable"]
    unp_items = [i for i in cq_items if i["check_name"] == "pgdorm.sql_coverage.unprobeable"]
    assert len(branch_items) == 9
    assert all(i["severity"] == "minor" for i in branch_items)
    assert len(unp_items) == 1
    assert unp_items[0]["severity"] == "major"
    assert "volatile_function:random" in unp_items[0]["description"]
    descs = [i["description"] for i in branch_items]
    for needle in (
        "always true",
        "always false",
        "never evaluated",
        "case_arm:when[1]): col_6 > 0",
    ):
        assert any(needle in d for d in descs)

    q_ack_unp = make_query(
        "ackskip0000000001",
        "SELECT uuidv7()",
        callsites=(cs_def,),
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason="live health probe",
    )
    assert (
        json.loads(
            SqlCoverageReport(queries=(q4_full, q_ack_unp)).to_codequality(base_dir=root_dir)
        )
        == []
    )

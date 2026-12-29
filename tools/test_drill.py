"""Hermetic unit tests for `tools/drill.py` and `tools/drill_plugin.py`."""

import json
from pathlib import Path

import drill
import drill_plugin as dp
from pgdorm.query._internal import FlatIntoTarget, NestedIntoPlan, NestedIntoTarget, TuplePostTarget
from tests.test_support.dorm import BookingStatusType, Payment, Region


def test_classify_target_label_covers_all_target_kinds() -> None:
    assert dp.classify_target_label(Region) == "table Region"
    assert dp.classify_target_label(Payment) == "STI Payment"
    assert dp.classify_target_label(BookingStatusType) == "TypeTable BookingStatusType"
    assert dp.classify_target_label(dict) == "model dict"
    assert dp.classify_target_label(FlatIntoTarget(model_cls=dict, posts=())) == "flat dict"
    plan = NestedIntoPlan(
        model_cls=Region,
        is_table=True,
        optional=False,
        presence_indices=(0,),
        scalars=(),
        children=(),
    )
    assert dp.classify_target_label(NestedIntoTarget(plan=plan)) == "nested Region"
    assert dp.classify_target_label(TuplePostTarget(posts=())) == "tuple_post"
    assert dp.classify_target_label(object()) == "object"


def test_load_summarize_outlier_detection_and_report_format(tmp_path: Path) -> None:
    f1 = tmp_path / "drill.1"
    f2 = tmp_path / "drill.2"
    lines_1 = [
        ["row", "table Region", 3, 300.0, "test_region"],
        ["row", "table Guest", 6, 660.0, "test_guest"],
        ["row", "STI Payment", 5, 22000.0, "test_sti"],
        ["compile", "Select", 80, 25.0, "test_region"],
        ["compile", "Select", 600, 210.0, "test_heavy_select"],
        ["skip", "bad", 0, 0.0, "ValueError"],
    ]
    # Worker 2 records a faster duplicate of Region (best time wins)
    lines_2 = [
        ["row", "table Region", 3, 270.0, "test_region"],
        ["compile", "Select", 80, 20.0, "test_region"],
    ]
    f1.write_text("\n".join(json.dumps(x) for x in lines_1) + "\n", encoding="utf-8")
    f2.write_text("\n".join(json.dumps(x) for x in lines_2) + "\n", encoding="utf-8")

    rows, compiles, skips = drill.load_drill_records([f1, f2])
    summary = drill.summarize_drill(rows, compiles, skips, threshold=5.0)
    assert len(summary.rows) == 3
    assert len(summary.compiles) == 2
    assert len(summary.skips) == 1
    assert summary.row_kind_medians["table"] == 100.0  # median of 90.0 and 110.0
    assert summary.rows[0].label == "STI Payment"
    assert summary.rows[0].ns_per_col == 4400.0

    # STI Payment is 44x the plain-table baseline (4400 / 100), so it is flagged as top outlier
    outlier_labels = [o.label for o in summary.outliers]
    assert outlier_labels[0] == "STI Payment"
    assert summary.outliers[0].ratio == 44.0

    report = drill.format_drill_report(summary, top=5)
    assert "STI Payment" in report
    assert "Outliers (>= 5.0x baseline)" in report
    assert "44.0x" in report


def test_coverage_gap_summary_and_formatting() -> None:
    live = [
        ("query/_ast/_select.py", "Select.where"),
        ("query/_ast/_select.py", "Select.distinct"),
        ("runtime/_pool/_pool.py", "Pool.stream"),
        ("migrate/_plan/_diff.py", "diff_schemas"),  # outside query/runtime gap table
    ]
    bench = [
        ("query/_ast/_select.py", "Select.where"),
    ]
    gaps = drill.summarize_coverage_gap(live, bench)
    by_pkg = {g.subpackage: g for g in gaps}
    assert by_pkg["query/_ast"].live_count == 2
    assert by_pkg["query/_ast"].bench_count == 1
    assert by_pkg["query/_ast"].missing == ("query/_ast/_select.py:Select.distinct",)
    assert by_pkg["runtime/_pool"].live_count == 1
    assert by_pkg["runtime/_pool"].bench_count == 0
    table = drill.format_coverage_gap(gaps, show_missing=5)
    assert "query/_ast" in table
    assert "runtime/_pool" in table
    assert "Select.distinct" in table

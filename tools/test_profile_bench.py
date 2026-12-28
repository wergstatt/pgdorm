"""Hermetic unit tests for `tools/profile_bench.py` (0 Docker, 0 host CLIs)."""

import json
from pathlib import Path

import pytest

import profile_bench as pb
from bench.worker import ALL_SCENARIOS


def test_scenario_repeats_matches_canonical_all_scenarios() -> None:
    assert tuple(pb.SCENARIO_REPEATS) == ALL_SCENARIOS
    assert pb.resolve_scenarios(None) == ALL_SCENARIOS
    assert pb.resolve_scenarios(["bulk_insert", "bulk_update", "bulk_insert"]) == (
        "bulk_insert",
        "bulk_update",
    )
    with pytest.raises(ValueError, match="Unknown scenario"):
        pb.resolve_scenarios(["not_a_real_scenario"])


def test_frame_normalization_and_classification() -> None:
    assert pb.normalize_frame("/workspace/python/pgdorm/runtime/_hydrate.py:ctor:42") == (
        "pgdorm/runtime/_hydrate.py:ctor:42"
    )
    assert pb.normalize_frame("/workspace/bench/metrics.py:measure_work:10") == (
        "bench/metrics.py:measure_work:10"
    )
    assert pb.normalize_frame("/opt/venv/lib/python3.15/site-packages/psycopg/pq.py:x:1") == (
        "psycopg/pq.py:x:1"
    )
    assert pb.classify_frame("pgdorm/runtime/_hydrate.py:ctor:42") == "pgdorm"
    assert pb.classify_frame("psycopg/types/array.py:dump:1") == "psycopg"
    assert pb.classify_frame("psycopg/_pipeline.py:BasePipeline.sync:120") == "psycopg"
    assert pb.classify_frame("pydantic/type_adapter.py:dump_json:1") == "pydantic"
    assert pb.classify_frame("typing.py:get_origin:1") == "stdlib"
    assert pb.classify_frame("__main__.py:<module>:1") == "stdlib"
    assert pb.classify_frame("<native>") == "native"
    assert pb.classify_frame("asyncio/base_events.py:run:1") == "stdlib"


def test_parse_collapsed_sanitizes_nul_filters_timed_and_formats_report(tmp_path: Path) -> None:
    collapsed = tmp_path / "bulk_insert.collapsed"
    lines = [
        # Startup stack and GC inside _run_one_sample should be excluded from timed stats.
        "tid:1;importlib:load:1;pgdorm/__init__.py:<module>:1 50",
        "tid:1;metrics.py:_run_one_sample:233;<GC> 40",
        "tid:1;metrics.py:_run_one_sample:234;/workspace/bench/metrics.py:read_counters:154 5",
        "tid:1;metrics.py:_run_one_sample:232;pgdorm_adapter.py:PgdormAdapter.clear_events:201 10",
        # Timed stack with NUL byte, basename pgdorm frames, and recursion.
        (
            "tid:1;metrics.py:_run_one_sample:238;worker.py:_run_bulk_insert.<locals>.op:204;"
            "_pg_codecs.py:_norm_array_param:10;"
            "_pg_codecs.py:_norm_array_param:10;"
            "_pg_dumpers.py:_dump_array_bin:5\x00 30"
        ),
        (
            "tid:1;metrics.py:_run_one_sample:238;worker.py:_run_bulk_insert.<locals>.op:204;"
            "_driver_conn.py:PgConnection.execute_batch:9;"
            "<native> 20"
        ),
        "malformed_line_without_count",
        "bad:stack not_an_int",
    ]
    collapsed.write_text("\n".join(lines) + "\n", encoding="utf-8")
    worker_json = tmp_path / "bulk_insert.worker.json"
    worker_json.write_text(
        json.dumps({"scenarios": {"bulk_insert": {"work": {"cpu_ms_median": 12.34}}}}),
        encoding="utf-8",
    )

    prof = pb.parse_collapsed_file("bulk_insert", collapsed, worker_json=worker_json, repeats=12)
    assert prof.total_samples == 155
    assert prof.timed_samples == 50
    assert prof.median_ms == pytest.approx(12.34)
    assert prof.buckets == {"pgdorm": 30, "native": 20}
    assert prof.pgdorm_leaves == {"_pg_dumpers.py:_dump_array_bin:5": 30}
    # Recursive frame counted once per stack, not twice.
    assert prof.pgdorm_inclusive["_pg_codecs.py:_norm_array_param:10"] == 30
    assert prof.pgdorm_inclusive["_driver_conn.py:PgConnection.execute_batch:9"] == 20

    report = pb.format_report([prof], out_dir=tmp_path)
    assert "bulk_insert" in report
    assert "12.34" in report
    assert "_pg_dumpers.py:_dump_array_bin:5" in report
    assert "Global Top 15 pgdorm Leaf Hotspots" in report
    assert "Global Top 15 pgdorm Inclusive Hotspots" in report


def test_build_worker_tachyon_cmd_and_cli_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cmd = pb.build_worker_tachyon_cmd(
        "bulk_insert",
        dsn="postgresql://postgres:postgres@127.0.0.1:5432/postgres",
        collapsed_path=tmp_path / "bulk_insert.collapsed",
        worker_json=tmp_path / "bulk_insert.worker.json",
        repeats=12,
        python="/usr/bin/python3",
    )
    assert cmd[:9] == [
        "/usr/bin/python3",
        "-m",
        "profiling.sampling",
        "run",
        "-r",
        "5khz",
        "--mode",
        "cpu",
        "--native",
    ]
    assert "--repeats" in cmd
    assert "12" in cmd

    seen: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        pb, "run_profile_bench", lambda sc: seen.append(pb.resolve_scenarios(sc)) or 0
    )
    assert pb.main([]) == 0
    assert seen[-1] == ALL_SCENARIOS
    assert pb.main(["bulk_insert", "copy_ingest"]) == 0
    assert seen[-1] == ("bulk_insert", "copy_ingest")
    assert pb.main(["bogus_scenario"]) == 2

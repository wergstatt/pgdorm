from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import assert_compiles, make_syrupy_extension, write_or_check_readme


class _Sample(pg.Table, name="sample"):
    sample_id: pg.Col[int] = pg.pk(default=pg.identity())
    created_at: pg.Col[datetime] = pg.col(default=pg.now())


def test_assert_compiles_metadata_and_mismatch() -> None:
    stmt = pg.select(_Sample).where(_Sample.sample_id == 42)
    compiled = assert_compiles(
        stmt,
        'SELECT "sample_id", "created_at"\nFROM "app"."sample"\nWHERE "sample_id" = $1',
        param_types=("BIGINT",),
        search_path="app",
        cacheable=True,
        requires_pg19=False,
    )
    assert compiled.param_types == ("BIGINT",)

    with pytest.raises(AssertionError, match="Compiled SQL mismatch"):
        assert_compiles(stmt, "SELECT 1")


def test_telemetry_minimal_adapters() -> None:
    class _SpanNoEnd:
        pass

    class _MinTracer:
        def start_span(self, name: str, *, attributes: dict[str, Any]) -> _SpanNoEnd:
            return _SpanNoEnd()

    flush = pg.WireFlushInfo(
        wave_index=0,
        sync_count=1,
        bytes_sent=1,
        bytes_recv=1,
        wall_us=1,
        pool_wait_us=0,
        statements=(),
    )
    pg.OtelTelemetry(_MinTracer()).on_flush(flush)
    pg.LoggingTelemetry(slow_query_ms=60_000.0, log_all=False).on_flush(flush)


def test_syrupy_extension_and_readme_checks(tmp_path: Path) -> None:
    ext_cls = make_syrupy_extension()
    ext = ext_cls()

    class _Loc:
        snapshot_name = "test_foo[pg18]"

    assert ext_cls.get_snapshot_name(test_location=_Loc(), index=2) == "test_foo.2"
    assert "<datetime(naive)>" in ext.serialize(_Sample(created_at=datetime(2026, 1, 1, 0, 0)))

    readme_p = tmp_path / "README.md"
    with pytest.raises(AssertionError, match="Missing generated artifact"):
        write_or_check_readme(readme_p, "# hi\n", update=False, check=True)
    write_or_check_readme(readme_p, "# hi\n", update=True, check=False)
    write_or_check_readme(readme_p, "# hi\n", update=False, check=True)
    write_or_check_readme(readme_p, "# hi\n", update=False, check=False)
    with pytest.raises(AssertionError, match="Artifact drift"):
        write_or_check_readme(readme_p, "# changed\n", update=False, check=True)

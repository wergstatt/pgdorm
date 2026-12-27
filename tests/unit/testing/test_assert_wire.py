"""Pure-unit tests for `pgdorm.testing.assert_wire()` (0 Docker, 100% branch coverage)."""

import importlib
import re
import subprocess
import sys

import pytest

from pgdorm.runtime import ExecutedStmtInfo, Trace, WireFlushInfo
from pgdorm.testing import assert_wire, contains, each, ge, le

_trace_mod = importlib.import_module("pgdorm.runtime._primitives._trace")
_emit_trace_flush = _trace_mod.emit_trace_flush


class _FakePool:
    def trace(self) -> Trace:
        return Trace(self)

    def emit(
        self,
        *stmts: ExecutedStmtInfo,
        sync_count: int = 1,
    ) -> None:
        _emit_trace_flush(
            id(self),
            WireFlushInfo(statements=stmts, sync_count=sync_count),
        )


async def test_assert_wire_passes_and_yields_trace() -> None:
    pool = _FakePool()

    async with assert_wire(
        pool,
        rtts=1,
        queries=2,
        max_queries=3,
        shapes=1,
        sql=("BEGIN", re.compile(r"SELECT \* FROM core\.region")),
        prepared_hits=True,
        no_n_plus_1=True,
    ) as tr:
        pool.emit(
            ExecutedStmtInfo(sql="BEGIN", shape_hash=0, prepared_hit=False),
            ExecutedStmtInfo(
                sql="SELECT * FROM core.region WHERE region_id = $1",
                op_tag="region.get",
                shape_hash=42,
                prepared_hit=True,
            ),
            sync_count=1,
        )

    assert tr.rtts == 1
    assert tr.statement_count == 2


async def test_assert_wire_supports_matchers_o1_shapes_and_zero_rtt() -> None:
    pool = _FakePool()

    async with assert_wire(pool, rtts=0, queries=0, shapes=0, max_queries=0):
        pass

    async with assert_wire(
        pool,
        rtts=le(2),
        queries=ge(2),
        shapes=1,
        sql=each(contains("region")),
        no_n_plus_1=3,
    ):
        for _ in range(2):
            pool.emit(
                ExecutedStmtInfo(
                    sql="SELECT * FROM core.region WHERE region_id = ANY($1)",
                    op_tag="region.batch",
                    shape_hash=99,
                    prepared_hit=True,
                ),
                sync_count=1,
            )


async def test_assert_wire_aggregates_failures_and_appends_trace_report() -> None:
    pool = _FakePool()

    async def _run_all_mismatches() -> None:
        async with assert_wire(
            pool,
            rtts=1,
            queries=1,
            max_queries=2,
            shapes=1,
            sql=("SELECT 1",),
            prepared_hits=True,
            no_n_plus_1=2,
        ):
            pool.emit(
                ExecutedStmtInfo(
                    sql="SELECT 1 FROM core.region",
                    op_tag="region.scan",
                    shape_hash=7,
                    prepared_hit=False,
                ),
                sync_count=1,
            )
            pool.emit(
                ExecutedStmtInfo(
                    sql="SELECT 1 FROM core.region",
                    op_tag="region.scan",
                    shape_hash=7,
                    prepared_hit=False,
                ),
                sync_count=1,
            )
            pool.emit(
                ExecutedStmtInfo(
                    sql="SELECT 2 FROM core.guest",
                    op_tag=None,
                    shape_hash=8,
                    prepared_hit=True,
                ),
                sync_count=1,
            )

    with pytest.raises(AssertionError) as exc_info:
        await _run_all_mismatches()

    msg = str(exc_info.value)
    assert "assert_wire() failed:" in msg
    assert "rtts: expected 1, got 3" in msg
    assert "queries: expected 1, got 3" in msg
    assert "max_queries: expected <= 2, got 3" in msg
    assert "shapes: expected 1, got 2" in msg
    assert "sql: expected length 1, got 3" in msg
    assert "prepared_hits: expected True, got False" in msg
    assert "no_n_plus_1: detected 2x region.scan" in msg
    assert "pgdorm Trace: 3 RTT(s), 3 stmt(s)" in msg

    async def _run_untagged_n_plus_1() -> None:
        async with assert_wire(pool, no_n_plus_1=2):
            for _ in range(2):
                pool.emit(ExecutedStmtInfo(sql="SELECT 1", shape_hash=555))

    # Untagged N+1 pattern falls back to shape:<hash> label in diagnostic.
    with pytest.raises(AssertionError, match=r"no_n_plus_1: detected 2x shape:555"):
        await _run_untagged_n_plus_1()


async def test_assert_wire_propagates_body_exception_without_masking() -> None:
    pool = _FakePool()

    with pytest.raises(RuntimeError, match="inner-boom"):
        async with assert_wire(pool, rtts=5):
            raise RuntimeError("inner-boom")


async def test_assert_wire_validation_errors() -> None:
    pool = _FakePool()

    class _BadTraceTarget:
        def trace(self) -> object:
            return "not-a-trace"

    with pytest.raises(TypeError, match=r"traceable pool or TestDB"):
        async with assert_wire(object(), rtts=1):  # ty: ignore[invalid-argument-type]
            pass  # pragma: no cover

    with pytest.raises(TypeError, match=r"to return Trace"):
        async with assert_wire(_BadTraceTarget(), rtts=1):  # ty: ignore[invalid-argument-type]
            pass  # pragma: no cover

    with pytest.raises(ValueError, match="requires at least one"):
        async with assert_wire(pool):
            pass  # pragma: no cover

    for bad_num in (-1, True, "1"):
        with pytest.raises(ValueError, match="rtts must be"):
            async with assert_wire(pool, rtts=bad_num):  # ty: ignore[invalid-argument-type]
                pass  # pragma: no cover
        with pytest.raises(ValueError, match="queries must be"):
            async with assert_wire(pool, queries=bad_num):  # ty: ignore[invalid-argument-type]
                pass  # pragma: no cover
        with pytest.raises(ValueError, match="max_queries must be"):
            async with assert_wire(pool, max_queries=bad_num):  # ty: ignore[invalid-argument-type]
                pass  # pragma: no cover
        with pytest.raises(ValueError, match="shapes must be"):
            async with assert_wire(pool, shapes=bad_num):  # ty: ignore[invalid-argument-type]
                pass  # pragma: no cover

    for bad_sql in ("SELECT 1", b"SELECT 1", 123):
        with pytest.raises(TypeError, match="sql must be"):
            async with assert_wire(pool, sql=bad_sql):  # ty: ignore[invalid-argument-type]
                pass  # pragma: no cover

    with pytest.raises(TypeError, match="prepared_hits must be bool"):
        async with assert_wire(pool, prepared_hits="yes"):  # ty: ignore[invalid-argument-type]
            pass  # pragma: no cover

    for bad_n1 in (1, 0, -2, "3"):
        with pytest.raises(ValueError, match="no_n_plus_1 must be"):
            async with assert_wire(pool, no_n_plus_1=bad_n1):  # ty: ignore[invalid-argument-type]
                pass  # pragma: no cover


def test_assert_wire_active_under_python_dash_o_and_no_pytest_import() -> None:
    res = subprocess.run(
        [
            sys.executable,
            "-O",
            "-c",
            "import asyncio, sys\n"
            "import pgdorm.testing as pgdt\n"
            "from pgdorm.runtime import Trace\n"
            "assert 'pytest' not in sys.modules\n"
            "class _P:\n"
            "    def trace(self):\n"
            "        return Trace(self)\n"
            "async def main():\n"
            "    try:\n"
            "        async with pgdt.assert_wire(_P(), rtts=1):\n"
            "            pass\n"
            "    except AssertionError:\n"
            "        return\n"
            "    raise SystemExit('assert_wire did not fail under -O')\n"
            "asyncio.run(main())\n",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr

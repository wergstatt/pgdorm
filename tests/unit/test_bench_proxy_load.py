"""Hermetic unit tests for delayed PgWireProxy, SubprocessPgWireProxy, and concurrent load math."""

import asyncio
import contextlib
import time

import pytest

from bench.load import LoadConfig, measure_async_load, measure_threaded_load, percentile_ms
from bench.proxy import PgWireProxy, WireStats
from bench.proxy_proc import SubprocessPgWireProxy

# Minimal fake PostgreSQL v3 frames:
# Startup packet: 8-byte length + protocol 196608 (0x00030000)
_STARTUP_PKT = (8).to_bytes(4, "big") + (196608).to_bytes(4, "big")
# Simple Query frame: 'Q' + len(4 + len(sql) + 1) + sql + NUL
_QUERY_PKT = b"Q" + (4 + 8 + 1).to_bytes(4, "big") + b"SELECT 1\x00"
# ReadyForQuery backend frame: 'Z' + len(5) + 'I'
_READY_PKT = b"Z" + (5).to_bytes(4, "big") + b"I"


async def _start_mock_pg_server() -> tuple[asyncio.Server, int]:
    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            startup = await reader.readexactly(8)
            assert startup == _STARTUP_PKT
            writer.write(_READY_PKT)
            await writer.drain()
            while True:
                hdr = await reader.readexactly(5)
                msg_len = int.from_bytes(hdr[1:5], "big")
                await reader.readexactly(msg_len - 4)
                writer.write(_READY_PKT)
                await writer.drain()
        except asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError:
            pass
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = int(server.sockets[0].getsockname()[1])
    return server, port


async def test_pg_wire_proxy_zero_delay_and_pipelined_delay_preservation() -> None:
    server, pg_port = await _start_mock_pg_server()
    proxy = PgWireProxy("127.0.0.1", pg_port, one_way_delay_ms=0.0)
    proxy_port = await proxy.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
        try:
            writer.write(_STARTUP_PKT)
            await writer.drain()
            assert await reader.readexactly(len(_READY_PKT)) == _READY_PKT

            # 1. Zero-delay parity: 3 sequential round trips count 3 RTTs.
            proxy.reset(capture_sql=True)
            for _ in range(3):
                writer.write(_QUERY_PKT)
                await writer.drain()
                assert await reader.readexactly(len(_READY_PKT)) == _READY_PKT
            await asyncio.sleep(0.01)
            snap0 = proxy.snapshot()
            assert snap0.rtts == 3
            assert snap0.sql_statements == ("SELECT 1", "SELECT 1", "SELECT 1")

            # 2. With 15ms one-way delay (30ms RTT):
            #    - 5 pipelined queries sent together take ~1 RTT (~30ms), NOT 5x (~150ms).
            proxy.set_delay(15.0)
            proxy.reset()
            t0 = time.perf_counter()
            writer.write(_QUERY_PKT * 5)
            await writer.drain()
            for _ in range(5):
                assert await reader.readexactly(len(_READY_PKT)) == _READY_PKT
            pipelined_ms = (time.perf_counter() - t0) * 1000.0
            assert 22.0 <= pipelined_ms < 100.0, (
                f"expected ~30ms pipelined RTT, got {pipelined_ms:.1f}ms"
            )
            await asyncio.sleep(0.01)
            assert proxy.snapshot().rtts == 1

            #    - 3 sequential queries take >= 3 RTTs (~90ms).
            proxy.reset()
            t1 = time.perf_counter()
            for _ in range(3):
                writer.write(_QUERY_PKT)
                await writer.drain()
                assert await reader.readexactly(len(_READY_PKT)) == _READY_PKT
            seq_ms = (time.perf_counter() - t1) * 1000.0
            assert seq_ms >= 75.0, f"expected >= 3x30ms sequential RTTs, got {seq_ms:.1f}ms"
            await asyncio.sleep(0.01)
            assert proxy.snapshot().rtts == 3
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
    finally:
        await proxy.close()
        server.close()
        await server.wait_closed()


async def test_subprocess_proxy_lifecycle_and_delay_control() -> None:
    server, pg_port = await _start_mock_pg_server()
    proxy = SubprocessPgWireProxy("127.0.0.1", pg_port, one_way_delay_ms=10.0)
    proxy_port = await proxy.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
        try:
            writer.write(_STARTUP_PKT)
            await writer.drain()
            assert await reader.readexactly(len(_READY_PKT)) == _READY_PKT

            await proxy.reset(capture_sql=True)
            t0 = time.perf_counter()
            writer.write(_QUERY_PKT)
            await writer.drain()
            assert await reader.readexactly(len(_READY_PKT)) == _READY_PKT
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            assert elapsed_ms >= 15.0

            snap = await proxy.snapshot()
            assert snap.rtts == 1
            assert snap.sql_statements == ("SELECT 1",)

            await proxy.set_delay(0.0)
            await proxy.reset()
            writer.write(_QUERY_PKT)
            await writer.drain()
            assert await reader.readexactly(len(_READY_PKT)) == _READY_PKT
            snap2 = await proxy.snapshot()
            assert snap2.rtts == 1
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
    finally:
        await proxy.close()
        server.close()
        await server.wait_closed()


async def test_load_harness_async_and_threaded_stats() -> None:
    assert percentile_ms([1.0, 2.0, 3.0, 4.0, 5.0], 50.0) == pytest.approx(3.0)
    assert percentile_ms([1.0, 2.0, 3.0, 4.0, 5.0], 95.0) == pytest.approx(5.0)
    assert percentile_ms([], 50.0) == 0.0

    rtts = 0

    async def _reset() -> None:
        nonlocal rtts
        rtts = 0

    async def _snap() -> WireStats:
        return WireStats(rtts=rtts, bytes_tx=100, bytes_rx=100)

    async def _async_op(seq: int) -> int:
        nonlocal rtts
        rtts += 2
        await asyncio.sleep(0.002)
        return seq

    cfg = LoadConfig(clients=4, pool_size=4, duration_s=0.12, warmup_s=0.05, rtt_delay_ms=1.0)
    stats = await measure_async_load(
        _async_op,
        cfg=cfg,
        reset_proxy=_reset,
        snapshot_proxy=_snap,
        measured_ping_ms=1.05,
        verify=_assert_pos,
    )
    assert stats.ops > 0
    assert stats.ops_per_sec > 0
    assert stats.rtts_per_op == pytest.approx(2.0)
    assert stats.p95_ms >= stats.p50_ms
    assert stats.to_dict()["measured_ping_ms"] == pytest.approx(1.05)

    def _sync_op(seq: int) -> int:
        nonlocal rtts
        rtts += 1
        time.sleep(0.002)
        return seq

    t_stats = await measure_threaded_load(
        _sync_op,
        cfg=cfg,
        reset_proxy=_reset,
        snapshot_proxy=_snap,
        measured_ping_ms=1.02,
        verify=_assert_pos,
    )
    assert t_stats.ops > 0
    assert t_stats.rtts_per_op == pytest.approx(1.0)
    assert t_stats.p95_ms >= t_stats.p50_ms


def _assert_pos(v: int) -> None:
    assert v > 0

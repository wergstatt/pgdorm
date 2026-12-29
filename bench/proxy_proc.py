"""Separate-process PostgreSQL wire proxy with configurable one-way network delay.

Runs `PgWireProxy` in its own Python subprocess so proxy scheduling and packet-delay timers
never share the GIL or CPU budget with the benchmarked ORM client process.
"""

import asyncio
import contextlib
import importlib
import json
import os
import statistics
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

import typer

from bench._cli import run_typer_app
from bench.proxy import PgWireProxy, WireStats

REPO_ROOT = Path(__file__).resolve().parent.parent


class SubprocessPgWireProxy:
    """Client controller for a separate-process `PgWireProxy` speaking JSON lines over stdio."""

    def __init__(
        self,
        target_host: str,
        target_port: int,
        *,
        one_way_delay_ms: float = 0.0,
    ) -> None:
        self._target_host = target_host
        self._target_port = target_port
        self._one_way_delay_ms = max(0.0, float(one_way_delay_ms))
        self._proc: subprocess.Popen[str] | None = None
        self.port: int = 0

    def _spawn_sync(self) -> int:
        env = os.environ.copy()
        py_path = f"{REPO_ROOT / 'python'}{os.pathsep}{REPO_ROOT}"
        if existing := env.get("PYTHONPATH"):
            py_path = f"{py_path}{os.pathsep}{existing}"
        env["PYTHONPATH"] = py_path
        cmd = [
            sys.executable,
            "-m",
            "bench.proxy_proc",
            "--target-host",
            self._target_host,
            "--target-port",
            str(self._target_port),
            "--one-way-delay-ms",
            f"{self._one_way_delay_ms:.6f}",
        ]
        self._proc = subprocess.Popen(
            cmd,
            cwd=REPO_ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        assert self._proc.stdout is not None
        ready_line = self._proc.stdout.readline()
        if not ready_line:
            err = self._proc.stderr.read() if self._proc.stderr is not None else ""
            raise RuntimeError(f"bench.proxy_proc failed to start: {err}")
        payload = json.loads(ready_line)
        self.port = int(payload["port"])
        return self.port

    async def start(self) -> int:
        if self._proc is not None:
            return self.port
        return await asyncio.to_thread(self._spawn_sync)

    def _send_cmd_sync(self, req: dict[str, Any]) -> dict[str, Any]:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            raise RuntimeError("SubprocessPgWireProxy is not running")
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        resp_line = proc.stdout.readline()
        if not resp_line:
            raise RuntimeError("bench.proxy_proc closed unexpectedly")
        out: dict[str, Any] = json.loads(resp_line)
        return out

    async def reset(self, *, capture_sql: bool = False) -> None:
        await asyncio.to_thread(self._send_cmd_sync, {"cmd": "reset", "capture_sql": capture_sql})

    async def set_delay(self, one_way_delay_ms: float) -> None:
        self._one_way_delay_ms = max(0.0, float(one_way_delay_ms))
        await asyncio.to_thread(
            self._send_cmd_sync,
            {"cmd": "set_delay", "one_way_delay_ms": self._one_way_delay_ms},
        )

    async def snapshot(self) -> WireStats:
        resp = await asyncio.to_thread(self._send_cmd_sync, {"cmd": "snapshot"})
        return WireStats(
            rtts=int(resp["rtts"]),
            bytes_tx=int(resp["bytes_tx"]),
            bytes_rx=int(resp["bytes_rx"]),
            sql_statements=tuple(str(s) for s in resp.get("sql_statements", ())),
        )

    async def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        with contextlib.suppress(Exception):
            await asyncio.to_thread(self._send_cmd_sync, {"cmd": "stop"})
        with contextlib.suppress(Exception):
            await asyncio.to_thread(proc.wait, 5.0)
        if proc.poll() is None:
            proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.to_thread(proc.wait, 2.0)


def measure_ping_ms(dsn: str, *, samples: int = 11) -> float:
    """Measure median wall-clock ms of sequential `SELECT 1` round trips through `dsn`."""
    psycopg = importlib.import_module("psycopg")
    times_ms: list[float] = []
    with psycopg.connect(dsn, autocommit=True) as conn, conn.cursor() as cur:
        # Warm up connection & prepared path.
        for _ in range(3):
            cur.execute("SELECT 1")
            cur.fetchone()
        for _ in range(max(1, samples)):
            t0 = time.perf_counter_ns()
            cur.execute("SELECT 1")
            cur.fetchone()
            times_ms.append((time.perf_counter_ns() - t0) / 1e6)
    return round(float(statistics.median(times_ms)), 3)


def _serve_stdio_loop(proxy: PgWireProxy) -> None:
    sys.stdout.write(json.dumps({"port": proxy.port}) + "\n")
    sys.stdout.flush()
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req = json.loads(line)
        cmd = req.get("cmd")
        if cmd == "reset":
            proxy.reset(capture_sql=bool(req.get("capture_sql", False)))
            resp: dict[str, Any] = {"ok": True}
        elif cmd == "set_delay":
            proxy.set_delay(float(req.get("one_way_delay_ms", 0.0)))
            resp = {"ok": True}
        elif cmd == "snapshot":
            snap = proxy.snapshot()
            resp = {
                "rtts": snap.rtts,
                "bytes_tx": snap.bytes_tx,
                "bytes_rx": snap.bytes_rx,
                "sql_statements": list(snap.sql_statements),
            }
        elif cmd == "stop":
            sys.stdout.write(json.dumps({"ok": True}) + "\n")
            sys.stdout.flush()
            return
        else:
            resp = {"error": f"unknown cmd: {cmd!r}"}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


async def _run_proxy_server(host: str, port: int, one_way_delay_ms: float) -> None:
    proxy = PgWireProxy(host, port, one_way_delay_ms=one_way_delay_ms)
    await proxy.start()
    try:
        await asyncio.to_thread(_serve_stdio_loop, proxy)
    finally:
        await proxy.close()


_APP = typer.Typer(
    name="python -m bench.proxy_proc",
    help="Separate-process PostgreSQL wire proxy for benchmark load runs.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
)


@_APP.command()
def _cli(
    target_host: Annotated[str, typer.Option("--target-host")],
    target_port: Annotated[int, typer.Option("--target-port")],
    one_way_delay_ms: Annotated[float, typer.Option("--one-way-delay-ms")] = 0.0,
) -> None:
    asyncio.run(_run_proxy_server(target_host, target_port, one_way_delay_ms))


def main(argv: Sequence[str] | None = None) -> int:
    return run_typer_app(_APP, argv)


if __name__ == "__main__":
    raise SystemExit(main())

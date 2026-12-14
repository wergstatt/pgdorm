import asyncio
import json
import os
import signal
import struct
import sys
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.testing as pg_testing
import pgdorm.typing as pg_typing
from pgdorm.enums import SqlBranchKind
from pgdorm.testing import (
    ProxyStats,
    SqlBranch,
    SqlCallsite,
    SqlCoverageProxy,
    SqlCoverageReport,
    SqlQueryCoverage,
)
from pgdorm.typing import SqlReportTargets

pytestmark = pytest.mark.unit

_FAKE_DSN = "postgresql://postgres:pw@127.0.0.1:5432/db"


def _pg_msg(tag: bytes, payload: bytes) -> bytes:
    return tag + struct.pack("!i", len(payload) + 4) + payload


def _pg_error(sqlstate: str, message: str) -> bytes:
    body = b"SERROR\x00C" + sqlstate.encode() + b"\x00M" + message.encode() + b"\x00\x00"
    return _pg_msg(b"E", body)


async def _serve_loopback_pg(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    fail_probes: bool,
) -> None:
    try:
        while True:
            hdr = await reader.readexactly(8)
            length, code = struct.unpack("!ii", hdr)
            if code == 80_877_103:
                writer.write(b"N")
                await writer.drain()
                continue
            if length > 8:
                await reader.readexactly(length - 8)
            break
        writer.write(
            _pg_msg(b"R", struct.pack("!i", 0))
            + _pg_msg(b"S", b"server_version\x0019.0\x00")
            + _pg_msg(b"Z", b"I")
        )
        await writer.drain()
        tx_status = b"I"
        parsed_sql: dict[str, str] = {}
        portal_stmt: dict[str, str] = {}
        sync_err = False
        while True:
            tag_len = await reader.readexactly(5)
            tag = tag_len[:1]
            length = struct.unpack("!i", tag_len[1:])[0]
            payload = await reader.readexactly(length - 4) if length > 4 else b""
            if tag == b"X":
                break
            if tag == b"Q":
                writer.write(_pg_msg(b"C", b"SELECT 1\x00") + _pg_msg(b"Z", tx_status))
                await writer.drain()
            elif tag == b"P" and not sync_err:
                parts = payload.split(b"\x00", 2)
                parsed_sql[parts[0].decode()] = parts[1].decode()
                writer.write(_pg_msg(b"1", b""))
            elif tag == b"B" and not sync_err:
                parts = payload.split(b"\x00", 2)
                portal_stmt[parts[0].decode()] = parts[1].decode()
                writer.write(_pg_msg(b"2", b""))
            elif tag == b"D" and not sync_err:
                writer.write(_pg_msg(b"n", b""))
            elif tag == b"E" and not sync_err:
                pname = payload.split(b"\x00", 1)[0].decode()
                sql = parsed_sql.get(portal_stmt.get(pname, ""), "")
                upper = sql.strip().upper()
                if upper.startswith("BEGIN"):
                    tx_status = b"T"
                    writer.write(_pg_msg(b"C", b"BEGIN\x00"))
                elif upper.startswith("COMMIT"):
                    tx_status = b"I"
                    writer.write(_pg_msg(b"C", b"COMMIT\x00"))
                elif upper.startswith("ROLLBACK TO SAVEPOINT"):
                    tx_status = b"T"
                    writer.write(_pg_msg(b"C", b"ROLLBACK\x00"))
                elif upper.startswith("ROLLBACK"):
                    tx_status = b"I"
                    writer.write(_pg_msg(b"C", b"ROLLBACK\x00"))
                elif upper.startswith("SAVEPOINT"):
                    writer.write(_pg_msg(b"C", b"SAVEPOINT\x00"))
                elif upper.startswith("RELEASE"):
                    writer.write(_pg_msg(b"C", b"RELEASE\x00"))
                elif fail_probes and "ARRAY[" in sql:
                    tx_status = b"E"
                    sync_err = True
                    writer.write(_pg_error("55P03", "synthetic probe error"))
                else:
                    writer.write(_pg_msg(b"C", b"SELECT 0\x00"))
            elif tag == b"C" and not sync_err:
                writer.write(_pg_msg(b"3", b""))
            elif tag == b"S":
                sync_err = False
                writer.write(_pg_msg(b"Z", tx_status))
                await writer.drain()
    except asyncio.IncompleteReadError, ConnectionResetError:
        pass
    finally:
        writer.close()


async def _send_simple_query(host: str, port: int, sql: str) -> None:
    reader, writer = await asyncio.open_connection(host, port)
    startup_body = struct.pack("!i", 196_608) + b"user\x00postgres\x00database\x00db\x00\x00"
    writer.write(struct.pack("!i", len(startup_body) + 4) + startup_body)
    await writer.drain()
    while True:
        hdr = await reader.readexactly(5)
        length = struct.unpack("!i", hdr[1:])[0]
        if length > 4:
            await reader.readexactly(length - 4)
        if hdr[:1] == b"Z":
            break
    writer.write(_pg_msg(b"Q", sql.encode() + b"\x00"))
    await writer.drain()
    while True:
        hdr = await reader.readexactly(5)
        length = struct.unpack("!i", hdr[1:])[0]
        if length > 4:
            await reader.readexactly(length - 4)
        if hdr[:1] == b"Z":
            break
    writer.write(_pg_msg(b"X", b""))
    await writer.drain()
    writer.close()
    await writer.wait_closed()


async def test_proxy_src_comment_callsites_and_cli_probe_error_gate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = await asyncio.start_server(
        lambda r, w: _serve_loopback_pg(r, w, fail_probes=True),
        "127.0.0.1",
        0,
    )
    port = server.sockets[0].getsockname()[1]
    trust_dsn = f"postgresql://postgres@127.0.0.1:{port}/db?sslmode=disable"
    try:
        async with SqlCoverageProxy(trust_dsn, root=tmp_path) as proxy:
            await _send_simple_query(
                proxy.listen_host,
                proxy.listen_port,
                "/* src:src/storage/mgr.cpp:128 (LoadFiles) */ SELECT 1",
            )
            await _send_simple_query(
                proxy.listen_host,
                proxy.listen_port,
                "/* src:src/app.go:19 */ SELECT 2, 3",
            )
        report = proxy.report()
        files = {(cs.file, cs.line, cs.function) for q in report.queries for cs in q.callsites}
        assert ("src/storage/mgr.cpp", 128, "LoadFiles") in files
        assert ("src/app.go", 19, "<sql>") in files

        # Exercise `pgdorm sql-cov --fail-on-probe-error` with trust DSN.
        probe_err_script = (
            "import asyncio, os, struct\n"
            "async def main():\n"
            "    host, port = os.environ['PGHOST'], int(os.environ['PGPORT'])\n"
            "    r, w = await asyncio.open_connection(host, port)\n"
            "    startup = b'user\\x00postgres\\x00database\\x00db\\x00\\x00'\n"
            "    body = struct.pack('!i', 196608) + startup\n"
            "    w.write(struct.pack('!i', len(body) + 4) + body)\n"
            "    await w.drain()\n"
            "    while True:\n"
            "        h = await r.readexactly(5)\n"
            "        n = struct.unpack('!i', h[1:])[0]\n"
            "        if n > 4: await r.readexactly(n - 4)\n"
            "        if h[:1] == b'Z': break\n"
            "    q = b'SELECT a FROM t WHERE a > 1\\x00'\n"
            "    w.write(b'Q' + struct.pack('!i', len(q) + 4) + q)\n"
            "    await w.drain()\n"
            "    while True:\n"
            "        h = await r.readexactly(5)\n"
            "        n = struct.unpack('!i', h[1:])[0]\n"
            "        if n > 4: await r.readexactly(n - 4)\n"
            "        if h[:1] == b'Z': break\n"
            "    w.write(b'X' + struct.pack('!i', 4))\n"
            "    await w.drain()\n"
            "    w.close()\n"
            "asyncio.run(main())\n"
        )
        rc = await pgm.run_cli(
            [
                "sql-cov",
                "--dsn",
                trust_dsn,
                "--fail-on-probe-error",
                "--",
                sys.executable,
                "-c",
                probe_err_script,
            ]
        )
        assert rc == 1
        assert "--fail-on-probe-error" in capsys.readouterr().err

        # Exercise in-process daemon mode shutdown via SIGTERM.
        daemon_task = asyncio.create_task(pgm.run_cli(["sql-cov", "--dsn", trust_dsn]))
        for _ in range(100):
            if "Listening on postgresql://" in capsys.readouterr().err:
                break
            await asyncio.sleep(0.02)
        os.kill(os.getpid(), signal.SIGTERM)
        assert await asyncio.wait_for(daemon_task, timeout=10.0) == 0
    finally:
        server.close()
        await server.wait_closed()


def _sample_report(tmp_path: Path) -> SqlCoverageReport:
    b_true = SqlBranch(
        branch_id="where_pred:0:true",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="true",
        sql_fragment='"a" > $1',
        description="predicate evaluates to TRUE",
        decision_id=1,
    )
    b_false = SqlBranch(
        branch_id="where_pred:0:false",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="false",
        sql_fragment='"a" > $1',
        description="predicate evaluates to FALSE",
        decision_id=1,
    )
    q_probed = SqlQueryCoverage(
        shape_hash="0000000000000001",
        sql='SELECT "a"\n\nFROM "t"\nWHERE "a" > $1',
        op_tag="items.load",
        callsites=(SqlCallsite(file=str(tmp_path / "app.py"), line=42, function="load_items"),),
        branches=(b_true, b_false),
        hit_mask=0b01,
        hit_counts=(3, 0),
        executions=3,
        probe_sql='SELECT ARRAY[bool_or("a" > $1), bool_or(NOT ("a" > $1))] FROM "t";',
        probe_timing="read_only",
    )
    q_fallback_counts = SqlQueryCoverage(
        shape_hash="0000000000000002",
        sql='SELECT "a" FROM "t" WHERE "a" = $1',
        branches=(b_true, b_false),
        hit_mask=0b11,
        hit_counts=(),
        executions=1,
        probe_sql=None,
        probe_timing=None,
    )
    q_unprobeable = SqlQueryCoverage(
        shape_hash="0000000000000003",
        sql="SELECT clock_timestamp()",
        executions=1,
        unprobeable_reason="volatile_function:clock_timestamp",
    )
    return SqlCoverageReport(
        queries=(q_probed, q_fallback_counts, q_unprobeable),
        root=str(tmp_path),
    )


def test_to_probes_sql_renders_all_query_kinds(tmp_path: Path) -> None:
    report = _sample_report(tmp_path)
    rendered = report.to_probes_sql(base_dir=tmp_path)
    assert "-- pgdorm SQL Branch Coverage Probes (3/4 branches, 75.0%)" in rendered
    assert "op_tag=items.load" in rendered
    assert "-- callsite: app.py:42 (load_items)" in rendered
    assert "[HIT x3] where_predicate:true" in rendered
    assert "[MISS] where_predicate:false" in rendered
    assert 'SELECT ARRAY[bool_or("a" > $1), bool_or(NOT ("a" > $1))] FROM "t";' in rendered
    assert "-- (no SQL probe: result-derived or branchless)" in rendered
    assert "-- (unprobeable: volatile_function:clock_timestamp)" in rendered
    assert "\n--\n" in rendered


def test_sql_report_targets_parse_and_write(tmp_path: Path) -> None:
    default_on = SqlReportTargets.parse((), default_term_missing=True)
    assert default_on.show_term is True
    assert default_on.show_missing is True
    assert default_on.needs_probe_sql is False

    default_off = SqlReportTargets.parse((), default_term_missing=False)
    assert default_off.show_term is False
    assert default_off.show_missing is False

    term_only = SqlReportTargets.parse(("term",), default_term_missing=False)
    assert term_only.show_term is True
    assert term_only.show_missing is False

    full = SqlReportTargets.parse(
        (
            "term-missing",
            f"json:{tmp_path / 'out' / 'cov.json'}",
            f"lcov:{tmp_path / 'out' / 'cov.lcov'}",
            f"cobertura:{tmp_path / 'out' / 'cov.xml'}",
            f"codequality:{tmp_path / 'out' / 'cq.json'}",
            f"probes:{tmp_path / 'out' / 'probes.sql'}",
        ),
        default_term_missing=False,
    )
    assert full.needs_probe_sql is True
    report = _sample_report(tmp_path)
    full.write_files(report, base_dir=tmp_path)
    default_off.write_files(report, base_dir=tmp_path)

    assert (tmp_path / "out" / "cov.json").is_file()
    assert (tmp_path / "out" / "cov.lcov").is_file()
    assert (tmp_path / "out" / "cov.xml").is_file()
    assert (tmp_path / "out" / "cq.json").is_file()
    assert "pgdorm SQL Branch Coverage Probes" in (tmp_path / "out" / "probes.sql").read_text(
        encoding="utf-8"
    )

    with pytest.raises(ValueError, match="non-empty file path"):
        SqlReportTargets.parse(("probes:   ",), default_term_missing=False)
    with pytest.raises(ValueError, match="Invalid SQL coverage report spec"):
        SqlReportTargets.parse(("xml:bad.xml",), default_term_missing=False)


async def test_proxy_lifecycle_errors_before_start() -> None:
    for sym in ("ProxyStats", "SqlCoverageProxy"):
        assert sym not in pg.__all__
        assert sym in pg_testing.__all__
        assert sym in pg_typing.__all__
    proxy = SqlCoverageProxy(_FAKE_DSN)
    assert ProxyStats().queries_observed == 0
    with pytest.raises(RuntimeError, match="not been started"):
        _ = proxy.listen_host
    with pytest.raises(RuntimeError, match="not been started"):
        _ = proxy.listen_port
    with pytest.raises(RuntimeError, match="not been started"):
        _ = proxy.dsn
    with pytest.raises(RuntimeError, match="not been started"):
        proxy.stats()
    with pytest.raises(RuntimeError, match="not been started"):
        proxy.report()
    with pytest.raises(RuntimeError, match="not been started"):
        proxy.reset()
    with pytest.raises(RuntimeError, match="not been started"):
        await proxy.refresh_catalog()
    await proxy.close()


async def test_sql_cov_cli_help_and_missing_dsn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert await pgm.run_cli(["--help"]) == 0
    assert "sql-cov" in capsys.readouterr().out
    assert await pgm.run_cli(["sql-cov", "--help"]) == 0
    assert "Loopback address" in capsys.readouterr().out

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    assert await pgm.run_cli(["sql-cov"]) == 1
    assert "no DSN configured" in capsys.readouterr().err


async def test_sql_cov_cli_validation_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert await pgm.run_cli(["sql-cov", "--help"]) == 0

    for bad_args in (
        ["sql-cov", "--dsn", _FAKE_DSN, "--fail-under", "101"],
        ["sql-cov", "--dsn", _FAKE_DSN, "--fail-under", "nan"],
        ["sql-cov", "--dsn", _FAKE_DSN, "--listen", "127.0.0.1"],
        ["sql-cov", "--dsn", _FAKE_DSN, "--listen", ":5432"],
        ["sql-cov", "--dsn", _FAKE_DSN, "--listen", "[::1]"],
        ["sql-cov", "--dsn", _FAKE_DSN, "--listen", "[]:5432"],
        ["sql-cov", "--dsn", _FAKE_DSN, "--listen", "127.0.0.1:abc"],
        ["sql-cov", "--dsn", _FAKE_DSN, "--listen", "127.0.0.1:70000"],
        ["sql-cov", "--dsn", _FAKE_DSN, "--report", "bogus:out.xml"],
        [
            "sql-cov",
            "--dsn",
            _FAKE_DSN,
            "--source-map",
            str(tmp_path / "missing.json"),
        ],
    ):
        rc = await pgm.run_cli(bad_args)
        assert rc == 2
        assert "Error:" in capsys.readouterr().err

    bad_payloads: list[object] = [
        ["not-an-obj"],
        {"shapes": []},
        {"shapes": {"aa": "bad"}},
        {"shapes": {"aa": {"file": "", "line": 1}}},
        {"shapes": {"aa": {"file": "a.c", "line": 0}}},
        {"shapes": {"aa": {"file": "a.c", "line": True}}},
        {"shapes": {"aa": {"file": "a.c", "line": 1, "function": 5}}},
        {"shapes": {"aa": [123]}},
        {"patterns": {}},
        {"patterns": [123]},
        {"patterns": [{"regex": 123, "file": "a.c", "line": 1}]},
        {"patterns": [{"contains": 123, "file": "a.c", "line": 1}]},
        {"patterns": [{"file": "a.c", "line": 1}]},
    ]
    for idx, payload in enumerate(bad_payloads):
        bad_file = tmp_path / f"bad_{idx}.json"
        bad_file.write_text(json.dumps(payload), encoding="utf-8")
        rc = await pgm.run_cli(["sql-cov", "--dsn", _FAKE_DSN, "--source-map", str(bad_file)])
        assert rc == 2
        assert "Error:" in capsys.readouterr().err


async def test_sql_cov_cli_clears_conflicting_libpq_tls_and_hostaddr_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stale_keys = (
        "PGHOSTADDR",
        "PGCHANNELBINDING",
        "PGSSLNEGOTIATION",
        "PGSSLROOTCERT",
        "PGSSLCERT",
        "PGSSLKEY",
    )
    for key in stale_keys:
        monkeypatch.setenv(key, "stale-value")

    server = await asyncio.start_server(
        lambda r, w: _serve_loopback_pg(r, w, fail_probes=False),
        "127.0.0.1",
        0,
    )
    port = server.sockets[0].getsockname()[1]
    trust_dsn = f"postgresql://alice:pw%21@127.0.0.1:{port}/appdb?sslmode=disable"
    check_script = (
        "import os\n"
        "for k in ('PGHOSTADDR', 'PGCHANNELBINDING', 'PGSSLNEGOTIATION', "
        "'PGSSLROOTCERT', 'PGSSLCERT', 'PGSSLKEY'):\n"
        "    assert k not in os.environ, k\n"
        "assert os.environ['PGHOST'] == '127.0.0.1'\n"
        "assert os.environ['PGSSLMODE'] == 'disable'\n"
        "assert os.environ['PGUSER'] == 'alice'\n"
        "assert os.environ['PGPASSWORD'] == 'pw!'\n"
        "assert os.environ['PGDATABASE'] == 'appdb'\n"
        "assert 'sslmode=disable' in os.environ['DATABASE_URL']\n"
    )
    try:
        rc = await pgm.run_cli(
            [
                "sql-cov",
                "--dsn",
                trust_dsn,
                "--",
                sys.executable,
                "-c",
                check_script,
            ]
        )
        assert rc == 0
    finally:
        server.close()
        await server.wait_closed()

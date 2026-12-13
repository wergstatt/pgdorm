"""Live PG 19 integration tests for `SqlCoverageProxy` and `pgdorm sql-cov` CLI."""

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import signal
import struct
import sys
import time
from contextlib import suppress
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pyarrow as pa
import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageReport,
    SqlQueryCoverage,
    TestDB,
)
from pgdorm_wirecov import ProxyStats, SqlCoverageProxy
from tests.test_support.dorm import Dormitory, Guest, Room, RoomCategory, Species

pytestmark = [pytest.mark.integration, pytest.mark.pool_mode("direct")]


async def test_sql_coverage_proxy_extended_dml_copy_and_reports_live(
    dorm_db: TestDB,
    tmp_path: Path,
) -> None:
    proxy = SqlCoverageProxy(
        dorm_db.dsn,
        capture_probe_sql=True,
        root=tmp_path,
    )
    async with proxy:
        assert proxy.listen_host == "127.0.0.1"
        assert proxy.listen_port > 0
        assert f":{proxy.listen_port}/" in proxy.dsn
        assert "sslmode=disable" in proxy.dsn

        with pytest.raises(RuntimeError, match="already running"):
            await proxy.start()

        async with await pg.Pool.connect(proxy.dsn, search_path=dorm_db.schema) as pool:
            # Seed Dormitory + Room + Guests through the proxy (INSERT + ON CONFLICT).
            dorm = await pool.one(
                pg.insert(Dormitory)
                .values(
                    Dormitory(
                        code="LIS",
                        name="Lisbon House",
                        city="Lisbon",
                        country="PT",
                        timezone="Europe/Lisbon",
                        city_tax=Decimal("4.00"),
                        opened_on=date(2024, 5, 1),
                    )
                )
                .returning(Dormitory)
            )
            await pool.one(
                pg.insert(Room)
                .values(
                    Room(
                        dormitory_id=dorm.dormitory_id,
                        number="101",
                        floor=1,
                        room_category_type_id=RoomCategory.BUNK,
                        max_guests=4,
                    )
                )
                .returning(Room)
            )
            await pool.all(
                pg.insert_many(
                    Guest,
                    [
                        Guest(
                            email="dumbo@savanna.org",
                            first_name="Dumbo",
                            last_name="Flyer",
                            species_type_id=Species.SAVANNA,
                            country="PT",
                            peanut_points=80,
                        ),
                        Guest(
                            email="tambo@forest.org",
                            first_name="Tambo",
                            last_name="Shade",
                            species_type_id=Species.FOREST,
                            country="KE",
                            peanut_points=10,
                        ),
                    ],
                )
                .on_conflict_do_update(Guest.email, by_name=True)
                .returning(Guest.guest_id)
            )

            # SELECT with WHERE + CASE + COALESCE + LEFT JOIN.
            tier = pg.case((Guest.peanut_points >= 50, pg.lit("vip")), else_=pg.lit("regular"))
            rows = await pool.all(
                pg.select(Guest)
                .columns(Guest.guest_id, tier, pg.coalesce(Guest.phone, pg.lit("none")))
                .where((Guest.country == "PT") | (Guest.peanut_points >= 0))
                .order_by(Guest.guest_id.asc())
                .tag("proxy.guest_tiers")
            )
            assert len(rows) == 2

            join_rows = await pool.all(
                pg.select(Dormitory)
                .left_join(Room)
                .columns(Dormitory.code, Room.number)
                .order_by(Dormitory.dormitory_id.asc())
            )
            assert len(join_rows) == 1

            # Pipelined UPDATE (matched + 0-row) inside explicit transaction.
            async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
                h_hit = pipe.add(
                    pg.update(Guest)
                    .set(peanut_points=Guest.peanut_points + 5)
                    .where(Guest.email == "dumbo@savanna.org")
                    .returning(Guest.guest_id)
                )
                h_miss = pipe.add(
                    pg.update(Guest)
                    .set(peanut_points=Guest.peanut_points + 5)
                    .where(Guest.email == "ghost@savanna.org")
                    .returning(Guest.guest_id)
                )
            assert len(h_hit.all()) == 1
            assert h_miss.all() == []

            # Aborted tx ('E') guard: error inside tx, follow-up query in 'E', then rollback.
            dup_dorm = Dormitory(
                code="LIS",
                name="Dup",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
            async with pool.transaction() as tx:
                with pytest.raises(pg.UniqueViolationError):
                    await tx.one(pg.insert(Dormitory).values(dup_dorm).returning(Dormitory))
                with pytest.raises(pg.PostgresError):
                    await tx.all(pg.select(Dormitory).where(Dormitory.code == "LIS"))

            # COPY TO STDOUT through proxy (parameter-free Select with IS NULL branch).
            copy_stream = await pool.copy_to_arrow(
                pg.select(Guest)
                .columns(Guest.email, Guest.peanut_points)
                .where(Guest.phone.is_null())
            )
            copied_table = pa.table(copy_stream)
            assert copied_table.num_rows == 2

            await proxy.refresh_catalog()

        live_stats = proxy.stats()
        assert isinstance(live_stats, ProxyStats)
        assert live_stats.connections_accepted >= 1
        assert live_stats.queries_probed >= 5
        assert live_stats.probe_errors == 0

    # Report and stats remain readable after `close()` (and repeated `close()` is idempotent).
    await proxy.close()
    final_stats = proxy.stats()
    assert final_stats.queries_probed == live_stats.queries_probed

    def _resolve_callsite(q: SqlQueryCoverage) -> tuple[SqlCallsite, ...]:
        if "guest" in q.sql:
            return (SqlCallsite(file=str(tmp_path / "guest_repo.cpp"), line=55, function="Guests"),)
        return ()

    report = proxy.report(callsite_resolver=_resolve_callsite)
    assert report.total_branches > 0
    assert report.covered_branches > 0
    assert report.probe_error_queries == ()

    kinds = {b.kind for q in report.queries for b in q.branches}
    assert SqlBranchKind.WHERE_PREDICATE in kinds
    assert SqlBranchKind.CASE_ARM in kinds
    assert SqlBranchKind.DML_MATCH in kinds

    probes_sql = report.to_probes_sql(base_dir=tmp_path)
    assert "-- pgdorm SQL Branch Coverage Probes" in probes_sql
    assert "guest_repo.cpp:55 (Guests)" in probes_sql
    assert "SELECT" in probes_sql
    assert "SF:guest_repo.cpp" in report.to_lcov(base_dir=tmp_path)
    assert "guest_repo.cpp" in report.to_cobertura(base_dir=tmp_path)
    assert json.loads(report.to_codequality(base_dir=tmp_path)) is not None

    roundtrip = SqlCoverageReport.from_json(report.to_json())
    assert roundtrip.total_branches == report.total_branches
    assert roundtrip.covered_branches == report.covered_branches

    proxy.reset()
    assert proxy.report().queries == ()


async def test_pgdorm_sql_cov_cli_wrapped_command_and_daemon_modes(
    dorm_db: TestDB,
    tmp_path: Path,
) -> None:
    json_out = tmp_path / "cli_cov.json"
    probes_out = tmp_path / "cli_probes.sql"
    lcov_out = tmp_path / "cli_cov.lcov"
    source_map = tmp_path / "smap.json"
    source_map.write_text(
        json.dumps(
            {
                "shapes": {
                    "0000000000000000": {"file": "app/by_shape.py", "line": 1, "function": "f"},
                },
                "patterns": [
                    {
                        "contains": "dormitory",
                        "regex": r"WHERE\s+",
                        "file": "app/dorm.py",
                        "line": 12,
                        "function": "list_dorms",
                    },
                    {
                        "contains": "never_matches_anything",
                        "file": "app/miss.py",
                        "line": 1,
                    },
                    {
                        "regex": r"never_matches_regex_12345",
                        "file": "app/miss2.py",
                        "line": 2,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    empty_map = tmp_path / "empty_map.json"
    empty_map.write_text("{}", encoding="utf-8")

    child_script = (
        "import asyncio, os, sys\n"
        "from datetime import date\n"
        "sys.path.insert(0, 'examples')\n"
        "import pgdorm as pg\n"
        "from tests.test_support.dorm import Dormitory\n"
        "async def main():\n"
        "    dsn = os.environ['DATABASE_URL']\n"
        f"    async with await pg.Pool.connect(dsn, search_path={dorm_db.schema!r}) as pool:\n"
        "        dorm = Dormitory(\n"
        "            code='CLI', name='CLI Dorm', city='Oporto', country='PT',\n"
        "            timezone='Europe/Lisbon', opened_on=date(2024, 5, 1),\n"
        "        )\n"
        "        await pool.one(pg.insert(Dormitory).values(dorm).returning(Dormitory))\n"
        "        rows = await pool.all(pg.select(Dormitory).where(Dormitory.code == 'CLI'))\n"
        "        assert len(rows) == 1\n"
        "        miss = await pool.all(pg.select(Dormitory).where(Dormitory.code == 'NONE'))\n"
        "        assert miss == []\n"
        "asyncio.run(main())\n"
    )

    rc = await pgm.run_cli(
        [
            "sql-cov",
            "--dsn",
            dorm_db.dsn,
            "--report",
            "term-missing",
            "--report",
            f"json:{json_out}",
            "--report",
            f"probes:{probes_out}",
            "--report",
            f"lcov:{lcov_out}",
            "--source-map",
            str(source_map),
            "--base-dir",
            str(tmp_path),
            "--fail-under",
            "50",
            "--",
            sys.executable,
            "-c",
            child_script,
        ]
    )
    assert rc == 0
    assert json_out.is_file()
    assert probes_out.is_file()
    assert lcov_out.is_file()
    loaded = SqlCoverageReport.from_json(json_out.read_text(encoding="utf-8"))
    assert loaded.covered_branches > 0
    assert "SF:app/dorm.py" in lcov_out.read_text(encoding="utf-8")

    # --json mode + non-zero child exit code propagation + quiet (no term) report mode.
    rc_fail = await pgm.run_cli(
        [
            "sql-cov",
            "--dsn",
            dorm_db.dsn,
            "--json",
            "--",
            sys.executable,
            "-c",
            "raise SystemExit(7)",
        ]
    )
    assert rc_fail == 7

    rc_gate = await pgm.run_cli(
        [
            "sql-cov",
            "--dsn",
            dorm_db.dsn,
            "--report",
            f"json:{tmp_path / 'empty.json'}",
            "--source-map",
            str(empty_map),
            "--fail-under",
            "10",
            "--",
            sys.executable,
            "-c",
            "pass",
        ]
    )
    assert rc_gate == 1

    # Partial branch coverage fails --fail-under 99 + volatile query fails --fail-on-unprobeable.
    partial_script = (
        "import asyncio, os, sys\n"
        "sys.path.insert(0, 'examples')\n"
        "import pgdorm as pg\n"
        "from tests.test_support.dorm import Dormitory\n"
        "async def main():\n"
        "    dsn = os.environ['DATABASE_URL']\n"
        f"    async with await pg.Pool.connect(dsn, search_path={dorm_db.schema!r}) as pool:\n"
        "        await pool.all(pg.select(Dormitory).where(Dormitory.code == 'CLI'))\n"
        "        await pool.one(pg.select_expr(pg.func('clock_timestamp')))\n"
        "asyncio.run(main())\n"
    )
    assert (
        await pgm.run_cli(
            [
                "sql-cov",
                "--dsn",
                dorm_db.dsn,
                "--fail-under",
                "99",
                "--",
                sys.executable,
                "-c",
                partial_script,
            ]
        )
        == 1
    )
    assert (
        await pgm.run_cli(
            [
                "sql-cov",
                "--dsn",
                dorm_db.dsn,
                "--fail-on-unprobeable",
                "--",
                sys.executable,
                "-c",
                partial_script,
            ]
        )
        == 1
    )

    # Daemon mode: start real child subprocess, read listening DSN from stderr, query it, SIGINT.
    daemon_json = tmp_path / "daemon.json"
    daemon_lcov = tmp_path / "daemon.lcov"
    daemon_probes = tmp_path / "daemon_probes.sql"
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "pgdorm.migrate",
        "sql-cov",
        "--dsn",
        dorm_db.dsn,
        "--report",
        f"json:{daemon_json}",
        "--report",
        f"lcov:{daemon_lcov}",
        "--report",
        f"probes:{daemon_probes}",
        "--source-map",
        str(source_map),
        "--base-dir",
        str(tmp_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stderr is not None
    first_line = (await asyncio.wait_for(proc.stderr.readline(), timeout=15.0)).decode("utf-8")
    assert "Listening on postgresql://" in first_line
    proxy_dsn = first_line.split("Listening on ", 1)[1].strip()
    async with await pg.Pool.connect(proxy_dsn, search_path=dorm_db.schema) as pool:
        await pool.all(pg.select(Dormitory).where(Dormitory.code == "CLI"))
    proc.send_signal(signal.SIGINT)
    await asyncio.wait_for(proc.wait(), timeout=15.0)
    assert proc.returncode == 0
    assert daemon_json.is_file()
    assert daemon_lcov.is_file()
    assert daemon_probes.is_file()
    daemon_report = SqlCoverageReport.from_json(daemon_json.read_text(encoding="utf-8"))
    assert daemon_report.covered_branches > 0
    assert "SF:app/dorm.py" in daemon_lcov.read_text(encoding="utf-8")
    assert "-- pgdorm SQL Branch Coverage Probes" in daemon_probes.read_text(encoding="utf-8")


def _pg_msg(tag: bytes, payload: bytes) -> bytes:
    return tag + struct.pack("!i", len(payload) + 4) + payload


def _cstr(text: str) -> bytes:
    return text.encode("utf-8") + b"\x00"


def _parse_frame(stmt: str, sql: str, oids: tuple[int, ...] = ()) -> bytes:
    body = _cstr(stmt) + _cstr(sql) + struct.pack("!h", len(oids))
    for pg_oid in oids:
        body += struct.pack("!i", pg_oid)
    return _pg_msg(b"P", body)


def _bind_frame(
    portal: str,
    stmt: str,
    formats: tuple[int, ...] = (),
    values: tuple[bytes | None, ...] = (),
) -> bytes:
    body = _cstr(portal) + _cstr(stmt) + struct.pack("!h", len(formats))
    for fmt in formats:
        body += struct.pack("!h", fmt)
    body += struct.pack("!h", len(values))
    for val in values:
        if val is None:
            body += struct.pack("!i", -1)
        else:
            body += struct.pack("!i", len(val)) + val
    body += struct.pack("!h", 0)
    return _pg_msg(b"B", body)


def _describe_frame(kind: bytes, name: str) -> bytes:
    return _pg_msg(b"D", kind + _cstr(name))


def _execute_frame(portal: str, max_rows: int = 0) -> bytes:
    return _pg_msg(b"E", _cstr(portal) + struct.pack("!i", max_rows))


def _close_frame(kind: bytes, name: str) -> bytes:
    return _pg_msg(b"C", kind + _cstr(name))


def _query_frame(sql: str) -> bytes:
    return _pg_msg(b"Q", _cstr(sql))


_SYNC_FRAME = _pg_msg(b"S", b"")
_FLUSH_FRAME = _pg_msg(b"H", b"")
_TERM_FRAME = _pg_msg(b"X", b"")


class _RawWireClient:
    """Minimal raw PG v3 socket client for testing proxy protocol state transitions."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.pid = 0
        self.secret = 0
        self.tx_status = b"I"

    @classmethod
    async def connect(
        cls,
        host: str,
        port: int,
        dsn: str,
        *,
        options: str | None = None,
    ) -> _RawWireClient:
        parsed = urlsplit(dsn)
        user = unquote(parsed.username or "postgres")
        password = unquote(parsed.password or "")
        database = unquote(parsed.path.lstrip("/"))
        reader, writer = await asyncio.open_connection(host, port)
        client = cls(reader, writer)
        writer.write(struct.pack("!ii", 8, 80_877_103))
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(1), timeout=5.0) == b"N"

        body = (
            struct.pack("!i", 196_608)
            + b"user\x00"
            + _cstr(user)
            + b"database\x00"
            + _cstr(database)
        )
        if options is not None:
            body += b"options\x00" + _cstr(options)
        body += b"\x00"
        writer.write(struct.pack("!i", len(body) + 4) + body)
        await writer.drain()
        await client._complete_startup(user, password)
        return client

    async def _complete_startup(self, user: str, password: str) -> None:
        while True:
            tag, payload = await self.read_frame()
            if tag == b"R":
                code = struct.unpack("!i", payload[:4])[0]
                if code == 3:
                    await self.send(_pg_msg(b"p", _cstr(password)))
                elif code == 5:
                    salt = payload[4:8]
                    inner = hashlib.md5(
                        (password + user).encode(), usedforsecurity=False
                    ).hexdigest()
                    outer = (
                        "md5"
                        + hashlib.md5(inner.encode() + salt, usedforsecurity=False).hexdigest()
                    )
                    await self.send(_pg_msg(b"p", _cstr(outer)))
                elif code == 10:
                    await self._scram_auth(password)
            elif tag == b"K":
                self.pid, self.secret = struct.unpack("!ii", payload[:8])
            elif tag == b"Z":
                self.tx_status = payload[:1]
                return
            elif tag == b"E":
                raise RuntimeError(f"PG startup error: {payload!r}")

    async def _scram_auth(self, password: str) -> None:
        nonce = base64.b64encode(secrets.token_bytes(18)).decode()
        bare = f"n=,r={nonce}"
        first = f"n,,{bare}".encode()
        await self.send(_pg_msg(b"p", b"SCRAM-SHA-256\x00" + struct.pack("!i", len(first)) + first))

        tag, payload = await self.read_frame()
        assert tag == b"R"
        assert struct.unpack("!i", payload[:4])[0] == 11
        srv_first = payload[4:].decode()
        parts = dict(item.split("=", 1) for item in srv_first.split(","))
        salted = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode(),
            base64.b64decode(parts["s"]),
            int(parts["i"]),
        )
        client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
        stored_key = hashlib.sha256(client_key).digest()
        final_wo = f"c=biws,r={parts['r']}"
        auth_msg = f"{bare},{srv_first},{final_wo}".encode()
        sig = hmac.new(stored_key, auth_msg, hashlib.sha256).digest()
        proof = bytes(a ^ b for a, b in zip(client_key, sig, strict=True))
        final_msg = f"{final_wo},p={base64.b64encode(proof).decode()}".encode()
        await self.send(_pg_msg(b"p", final_msg))

    async def send(self, data: bytes) -> None:
        self.writer.write(data)
        await self.writer.drain()

    async def read_frame(self, timeout: float = 5.0) -> tuple[bytes, bytes]:
        hdr = await asyncio.wait_for(self.reader.readexactly(5), timeout=timeout)
        length = struct.unpack("!i", hdr[1:])[0]
        payload = (
            await asyncio.wait_for(self.reader.readexactly(length - 4), timeout=timeout)
            if length > 4
            else b""
        )
        return hdr[:1], payload

    async def read_until_ready(self, timeout: float = 5.0) -> list[tuple[bytes, bytes]]:
        frames: list[tuple[bytes, bytes]] = []
        while True:
            tag, payload = await self.read_frame(timeout=timeout)
            frames.append((tag, payload))
            if tag == b"Z":
                self.tx_status = payload[:1]
                return frames

    async def simple(self, sql: str, timeout: float = 5.0) -> list[tuple[bytes, bytes]]:
        await self.send(_query_frame(sql))
        return await self.read_until_ready(timeout=timeout)

    async def close(self) -> None:
        with suppress(OSError):
            self.writer.write(_TERM_FRAME)
            await self.writer.drain()
        self.writer.close()
        with suppress(OSError):
            await self.writer.wait_closed()


async def _seed_dorm_guests(dsn: str, schema: str) -> None:
    async with await pg.Pool.connect(dsn, search_path=schema) as pool:
        await pool.all(
            pg.insert_many(
                Guest,
                [
                    Guest(
                        email="alpha@dorm.org",
                        first_name="Alpha",
                        last_name="One",
                        species_type_id=Species.SAVANNA,
                        country="PT",
                        peanut_points=10,
                    ),
                    Guest(
                        email="beta@dorm.org",
                        first_name="Beta",
                        last_name="Two",
                        species_type_id=Species.FOREST,
                        country="KE",
                        peanut_points=40,
                        phone="+254-1",
                    ),
                    Guest(
                        email="gamma@dorm.org",
                        first_name="Gamma",
                        last_name="Three",
                        species_type_id=Species.SAVANNA,
                        country="IN",
                        peanut_points=90,
                        phone="+91-2",
                    ),
                ],
            ).returning(Guest.guest_id)
        )


async def test_sql_coverage_proxy_wire_protocol_edge_cases_live(dorm_db: TestDB) -> None:
    await _seed_dorm_guests(dorm_db.dsn, dorm_db.schema)
    desk_opts = "-c search_path=desk"

    async with SqlCoverageProxy(dorm_db.dsn, capture_probe_sql=True) as proxy:
        c = await _RawWireClient.connect(
            proxy.listen_host, proxy.listen_port, dorm_db.dsn, options=desk_opts
        )
        try:
            # 1. Startup search_path on non-public desk schema: NOT NULL yields 2 branches.
            proxy.reset()
            f_nn = await c.simple("SELECT guest_id FROM guest WHERE peanut_points > 20")
            assert not any(t == b"E" for t, _ in f_nn), f_nn
            q_nn = [q for q in proxy.report().queries if "peanut_points" in q.sql]
            assert q_nn
            assert {b.outcome for b in q_nn[0].branches} == {"true", "false"}

            # 2. Failed tx ('E'), SAVEPOINT + DDL rollback, COMMIT-in-'E', Extended 'E' recovery.
            await c.simple("BEGIN")
            await c.simple("SAVEPOINT sp1")
            await c.simple("ALTER TABLE guest ADD COLUMN sp_tag TEXT NOT NULL DEFAULT 'a'")
            err_frames = await c.simple("SELECT 1/0")
            assert any(t == b"E" for t, _ in err_frames)
            assert c.tx_status == b"E"
            probed_in_e = proxy.stats().queries_probed
            await c.simple("SELECT guest_id FROM guest WHERE peanut_points > 0")
            assert proxy.stats().queries_probed == probed_in_e
            assert c.tx_status == b"E"
            await c.simple("ROLLBACK TO SAVEPOINT sp1")
            assert c.tx_status == b"T"
            await c.simple("ALTER TABLE guest ADD COLUMN sp_tag TEXT")
            proxy.reset()
            await c.simple("SELECT guest_id FROM guest WHERE sp_tag = 'a'")
            q_sp = [q for q in proxy.report().queries if "sp_tag" in q.sql]
            assert q_sp
            assert "unknown" in {b.outcome for b in q_sp[0].branches}
            await c.simple("SELECT 1/0")
            assert c.tx_status == b"E"
            await c.simple("COMMIT")
            assert c.tx_status == b"I"

            # Extended Query error -> 'E' -> Extended ROLLBACK recovery.
            await c.simple("BEGIN")
            await c.send(
                _parse_frame("", "SELECT 1 / (peanut_points - 10) FROM guest")
                + _bind_frame("", "")
                + _execute_frame("")
                + _SYNC_FRAME
            )
            await c.read_until_ready()
            assert c.tx_status == b"E"
            await c.send(
                _parse_frame("", "ROLLBACK")
                + _bind_frame("", "")
                + _execute_frame("")
                + _SYNC_FRAME
            )
            await c.read_until_ready()
            assert c.tx_status == b"I"

            # 3. COPY FROM STDIN (CopyFail in autocommit & tx + Flush COPY FROM STDIN)
            #    and COPY (<SELECT>) TO STDOUT (empty, binary, multi-chunk).
            copy_in_sql = (
                "COPY guest "
                "(email, first_name, last_name, species_type_id, country, preferences) FROM STDIN"
            )
            await c.send(_query_frame(copy_in_sql))
            assert (await c.read_frame())[0] == b"G"
            await c.send(
                _pg_msg(b"d", b"fail@dorm.org\tF\tL\t1\tPT\t{}\n") + _pg_msg(b"f", b"abort\x00")
            )
            assert any(t == b"E" for t, _ in await c.read_until_ready())
            assert c.tx_status == b"I"

            await c.send(
                _parse_frame("", copy_in_sql)
                + _bind_frame("", "")
                + _execute_frame("")
                + _FLUSH_FRAME
            )
            for exp in (b"1", b"2", b"G"):
                assert (await c.read_frame())[0] == exp
            await c.send(
                _pg_msg(b"d", b"flush@dorm.org\tFlush\tGuest\t1\tPT\t{}\n")
                + _pg_msg(b"c", b"")
                + _SYNC_FRAME
            )
            copy_fl = await c.read_until_ready()
            assert not any(t == b"E" for t, _ in copy_fl), copy_fl

            proxy.reset()
            empty_cp = await c.simple(
                "COPY (SELECT guest_id FROM guest WHERE peanut_points < 0) TO STDOUT"
            )
            assert [t for t, _ in empty_cp].count(b"d") == 0
            bin_cp = await c.simple(
                "COPY (SELECT guest_id, email FROM guest WHERE peanut_points > 0) "
                "TO STDOUT (FORMAT binary)"
            )
            assert b"".join(p for t, p in bin_cp if t == b"d").startswith(b"PGCOPY\n\xff\r\n\x00")
            chunk_cp = await c.simple(
                "COPY (SELECT guest_id, repeat('p', 600) FROM guest WHERE peanut_points >= 0) "
                "TO STDOUT"
            )
            assert len([p for t, p in chunk_cp if t == b"d"]) >= 4
            assert proxy.stats().copy_out_unwrapped >= 3

            # 4. Multi-statement 'Q' batch with DDL + UPDATE + COMMIT and mid-batch error rollback.
            proxy.reset()
            batch_ok = await c.simple(
                "BEGIN; "
                "CREATE TABLE batch_note (batch_note_id BIGINT PRIMARY KEY, code TEXT NOT NULL); "
                "INSERT INTO batch_note VALUES (1, 'a'), (2, 'b'); "
                "UPDATE batch_note SET code = 'c' WHERE code = 'a'; "
                "COMMIT;"
            )
            assert not any(t == b"E" for t, _ in batch_ok)
            assert c.tx_status == b"I"
            upd_q = [
                q for q in proxy.report().queries if "batch_note" in q.sql and "UPDATE" in q.sql
            ]
            assert upd_q
            assert {
                b.outcome for b in upd_q[0].branches if b.kind == SqlBranchKind.WHERE_PREDICATE
            } == {"true", "false"}

            batch_err = await c.simple(
                "INSERT INTO batch_note VALUES (3, 'x'); "
                "SELECT 1/0; "
                "INSERT INTO batch_note VALUES (4, 'y');"
            )
            assert any(t == b"E" for t, _ in batch_err)
            assert c.tx_status == b"I"
            cnt_frames = await c.simple("SELECT count(*) FROM batch_note WHERE batch_note_id >= 3")
            assert b"0" in next(p for t, p in cnt_frames if t == b"D")

            # 5. Extended Query: unnamed "" statement/portal preservation, PortalSuspended fetch
            #    loops (Flush & Sync), Flush BEGIN, Parse+Describe+Flush, double Flush after error,
            #    un-synced Parse+'Q', trailing Parse, duplicate Parse, LIMIT/OFFSET & binary/NULL.
            await c.send(
                _parse_frame("", "SELECT guest_id FROM guest WHERE peanut_points > $1", (23,))
                + _SYNC_FRAME
            )
            await c.read_until_ready()
            for bound_val in (struct.pack("!i", 5), struct.pack("!i", 500)):
                await c.send(
                    _bind_frame("", "", (1,), (bound_val,)) + _execute_frame("") + _SYNC_FRAME
                )
                assert not any(t == b"E" for t, _ in await c.read_until_ready())

            # Flush PortalSuspended fetch loop + closing Execute + Sync.
            await c.send(
                _parse_frame(
                    "s_cur",
                    "SELECT guest_id FROM guest WHERE peanut_points >= $1 ORDER BY guest_id",
                    (23,),
                )
                + _bind_frame("p_cur", "s_cur", (0,), (b"0",))
                + _execute_frame("p_cur", 1)
                + _FLUSH_FRAME
            )
            tags_fl: list[bytes] = []
            while True:
                t, _ = await c.read_frame()
                tags_fl.append(t)
                if t == b"s":
                    break
            assert tags_fl == [b"1", b"2", b"D", b"s"]
            await c.send(_execute_frame("p_cur", 0) + _close_frame(b"P", "p_cur") + _SYNC_FRAME)
            assert not any(t == b"E" for t, _ in await c.read_until_ready())

            # Flush BEGIN + Sync SELECT preserves active transaction ('T').
            await c.send(
                _parse_frame("", "BEGIN") + _bind_frame("", "") + _execute_frame("") + _FLUSH_FRAME
            )
            for exp in (b"1", b"2", b"C"):
                assert (await c.read_frame())[0] == exp
            await c.send(
                _parse_frame("", "SELECT guest_id FROM guest WHERE peanut_points > 0")
                + _bind_frame("", "")
                + _execute_frame("")
                + _SYNC_FRAME
            )
            assert not any(t == b"E" for t, _ in await c.read_until_ready())
            assert c.tx_status == b"T"
            await c.simple("ROLLBACK")

            # Parse+Describe+Flush -> Bind+Execute+Sync.
            await c.send(
                _parse_frame("s_pd", "SELECT guest_id FROM guest WHERE peanut_points > $1")
                + _describe_frame(b"S", "s_pd")
                + _FLUSH_FRAME
            )
            assert [(await c.read_frame())[0] for _ in range(3)] == [b"1", b"t", b"T"]
            await c.send(
                _bind_frame("", "s_pd", (1,), (struct.pack("!q", 10),))
                + _execute_frame("")
                + _SYNC_FRAME
            )
            assert not any(t == b"E" for t, _ in await c.read_until_ready())

            # Double Flush after Error before Sync + un-synced Parse followed by 'Q'.
            await c.send(
                _parse_frame("", "SELECT 1/0")
                + _bind_frame("", "")
                + _execute_frame("")
                + _FLUSH_FRAME
            )
            while (await c.read_frame())[0] != b"E":
                pass
            await c.send(_parse_frame("ignored_stmt", "SELECT 1") + _FLUSH_FRAME + _SYNC_FRAME)
            assert (await c.read_until_ready())[-1][0] == b"Z"

            await c.send(_parse_frame("s_pre_q", "SELECT 1") + _query_frame("SELECT 2"))
            pre_q = await c.read_until_ready()
            assert any(t == b"1" for t, _ in pre_q)

            # LIMIT $1 / OFFSET $2 (text, binary, NULL) + NULL & mixed binary/text + 1-RTT DML.
            await c.send(
                _parse_frame(
                    "s_lim",
                    "SELECT guest_id FROM guest WHERE phone = $1 OR peanut_points > $2 "
                    "ORDER BY guest_id LIMIT $3 OFFSET $4",
                    (25, 23, 20, 20),
                )
                + _SYNC_FRAME
            )
            await c.read_until_ready()
            for fmts, vals in (
                ((0, 0, 0, 0), (None, b"10", b"2", b"1")),
                (
                    (0, 1, 1, 1),
                    (b"+254-1", struct.pack("!i", 5), struct.pack("!q", 2), struct.pack("!q", 0)),
                ),
                ((0, 0, 0, 0), (None, b"0", None, None)),
            ):
                await c.send(
                    _bind_frame("", "s_lim", fmts, vals) + _execute_frame("") + _SYNC_FRAME
                )
                assert not any(t == b"E" for t, _ in await c.read_until_ready())

            await c.send(
                _parse_frame("", "UPDATE guest SET phone = $1 WHERE peanut_points = $2")
                + _bind_frame("", "", (0, 1), (b"+351-9", struct.pack("!q", 10)))
                + _describe_frame(b"S", "")
                + _execute_frame("")
                + _SYNC_FRAME
            )
            assert not any(t == b"E" for t, _ in await c.read_until_ready())

            # Duplicate Parse preserves existing prepared statement + trailing Parse after Execute.
            await c.send(
                _parse_frame("s_keep", "SELECT guest_id FROM guest WHERE peanut_points > $1", (23,))
                + _SYNC_FRAME
            )
            await c.read_until_ready()
            await c.send(_parse_frame("s_keep", "SELECT 999") + _SYNC_FRAME)
            assert any(t == b"E" for t, _ in await c.read_until_ready())
            proxy.reset()
            await c.send(
                _bind_frame("", "s_keep", (0,), (b"10",))
                + _execute_frame("")
                + _parse_frame("s_tail", "SELECT guest_id FROM guest WHERE country = $1", (25,))
                + _SYNC_FRAME
            )
            assert not any(t == b"E" for t, _ in await c.read_until_ready())
            await c.send(
                _bind_frame("", "s_tail", (0,), (b"PT",)) + _execute_frame("") + _SYNC_FRAME
            )
            assert not any(t == b"E" for t, _ in await c.read_until_ready())
            tail_sqls = [q.sql for q in proxy.report().queries]
            assert any("peanut_points" in s for s in tail_sqls)
            assert any("country" in s for s in tail_sqls)

            # 6. UPDATE schema-qualified target FROM unqualified pg_temp table (0 probe errors).
            await c.simple("BEGIN")
            await c.simple(
                'CREATE LOCAL TEMPORARY TABLE "update_data_tmp" '
                "(email TEXT, pts INTEGER) ON COMMIT DROP"
            )
            await c.simple("INSERT INTO \"update_data_tmp\" VALUES ('alpha@dorm.org', 15)")
            upd_tmp = await c.simple(
                'UPDATE desk.guest SET peanut_points = "update_data_tmp".pts '
                'FROM "update_data_tmp" '
                'WHERE guest.email = "update_data_tmp".email'
            )
            assert not any(t == b"E" for t, _ in upd_tmp), upd_tmp
            await c.simple("ROLLBACK")
            assert proxy.stats().probe_errors == 0
        finally:
            with suppress(Exception):
                await c.simple("ROLLBACK")
                await c.simple("DROP TABLE IF EXISTS batch_note")
            await c.close()

    # 7. include_pg_catalog=True loads pg_catalog attnotnull so NOT NULL system cols prune :unknown.
    async with SqlCoverageProxy(dorm_db.dsn, include_pg_catalog=True) as cat_proxy:
        cc = await _RawWireClient.connect(cat_proxy.listen_host, cat_proxy.listen_port, dorm_db.dsn)
        try:
            cat_frames = await cc.simple("SELECT relname FROM pg_catalog.pg_class WHERE oid > 0")
            assert not any(t == b"E" for t, _ in cat_frames), cat_frames
            cat_qs = [q for q in cat_proxy.report().queries if "pg_class" in q.sql]
            assert cat_qs
            assert {b.outcome for b in cat_qs[0].branches} == {"true", "false"}
            assert cat_proxy.stats().probe_errors == 0
        finally:
            await cc.close()


async def test_sql_coverage_proxy_concurrency_ddl_cancel_and_shutdown_live(
    dorm_db: TestDB,
) -> None:
    await _seed_dorm_guests(dorm_db.dsn, dorm_db.schema)
    desk_opts = "-c search_path=desk"

    proxy = SqlCoverageProxy(dorm_db.dsn)
    async with proxy:
        c1 = await _RawWireClient.connect(
            proxy.listen_host, proxy.listen_port, dorm_db.dsn, options=desk_opts
        )
        c2 = await _RawWireClient.connect(
            proxy.listen_host, proxy.listen_port, dorm_db.dsn, options=desk_opts
        )
        try:
            # Mid-session DDL adding NOT NULL vs nullable columns + cross-connection visibility.
            await c1.simple("ALTER TABLE guest ADD COLUMN badge_nn TEXT NOT NULL DEFAULT 'gold'")
            await c1.simple("ALTER TABLE guest ADD COLUMN nickname_opt TEXT")
            proxy.reset()
            await c2.simple("SELECT guest_id FROM guest WHERE badge_nn = 'gold'")
            q_nn = [q for q in proxy.report().queries if "badge_nn" in q.sql]
            assert q_nn
            assert {b.outcome for b in q_nn[0].branches} == {"true", "false"}

            proxy.reset()
            await c2.simple("SELECT guest_id FROM guest WHERE nickname_opt = 'nick'")
            q_opt = [q for q in proxy.report().queries if "nickname_opt" in q.sql]
            assert q_opt
            assert "unknown" in {b.outcome for b in q_opt[0].branches}

            # DEALLOCATE ALL and DISCARD ALL clear prepared statement cache cleanly.
            await c1.send(
                _parse_frame("s_re", "SELECT guest_id FROM guest WHERE peanut_points > 1")
                + _SYNC_FRAME
            )
            await c1.read_until_ready()
            await c1.simple("DEALLOCATE ALL")
            await c1.send(
                _parse_frame("s_re", "SELECT guest_id FROM guest WHERE country = 'PT'")
                + _bind_frame("", "s_re")
                + _execute_frame("")
                + _SYNC_FRAME
            )
            assert not any(t == b"E" for t, _ in await c1.read_until_ready())
            await c1.simple("DISCARD ALL")

            # Out-of-band CancelRequest cancels pg_sleep(10) promptly and leaves connection usable.
            t0 = time.monotonic()
            await c1.send(_query_frame("SELECT pg_sleep(10)"))
            await asyncio.sleep(0.25)
            _, cw = await asyncio.open_connection(proxy.listen_host, proxy.listen_port)
            cw.write(struct.pack("!iiii", 16, 80_877_102, c1.pid, c1.secret))
            await cw.drain()
            cw.close()
            cancel_frames = await c1.read_until_ready(timeout=4.0)
            assert time.monotonic() - t0 < 4.0
            assert any(t == b"E" for t, _ in cancel_frames)
            assert any(t == b"C" for t, _ in await c1.simple("SELECT 1"))

            # Concurrent client burst across 6 simultaneous connections.
            async def _worker(idx: int) -> None:
                wc = await _RawWireClient.connect(
                    proxy.listen_host, proxy.listen_port, dorm_db.dsn, options=desk_opts
                )
                try:
                    for step in range(4):
                        await wc.simple(
                            f"SELECT guest_id FROM guest WHERE peanut_points >= {idx + step}"
                        )
                        await wc.send(
                            _parse_frame(
                                "", "SELECT guest_id FROM guest WHERE peanut_points = $1", (23,)
                            )
                            + _bind_frame("", "", (1,), (struct.pack("!i", 10 * (step + 1)),))
                            + _execute_frame("")
                            + _SYNC_FRAME
                        )
                        assert not any(t == b"E" for t, _ in await wc.read_until_ready())
                finally:
                    await wc.close()

            await asyncio.gather(*(_worker(i) for i in range(6)))
            assert proxy.stats().probe_errors == 0
            deadline = time.monotonic() + 2.0
            while proxy.stats().connections_active != 2:
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.02)
            assert proxy.stats().connections_active == 2
            await c2.simple(
                "ALTER TABLE guest "
                "DROP COLUMN IF EXISTS badge_nn, DROP COLUMN IF EXISTS nickname_opt"
            )
        finally:
            # Leave c1 & c2 open until after proxy exits to verify clean task/connection teardown.
            pass

    # Clean shutdown with still-open connections must reap all active proxy tasks immediately.
    assert proxy.stats().connections_active == 0
    await c1.close()
    await c2.close()


async def test_proxy_like_escape_system_cols_correlated_and_merge_by_source(
    dorm_db: TestDB,
) -> None:
    d1, _d2 = await dorm_db.all(
        pg.insert_many(
            Dormitory,
            [
                Dormitory(
                    code="LX1",
                    name="100% Sunny",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("2.00"),
                    opened_on=date(2024, 5, 1),
                ),
                Dormitory(
                    code="LX2",
                    name="Plain Camp",
                    city="Porto",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("2.00"),
                    opened_on=date(2024, 5, 1),
                ),
            ],
        ).returning(Dormitory)
    )
    await dorm_db.one(
        pg.insert(Room)
        .values(
            Room(
                dormitory_id=d1.dormitory_id,
                number="101",
                floor=2,
                room_category_type_id=RoomCategory.BUNK,
                max_guests=4,
            )
        )
        .returning(Room)
    )

    async with SqlCoverageProxy(dorm_db.dsn) as proxy:
        # Verify raw wire queries: LIKE ESCAPE, ctid/xmin, correlated EXISTS, and MERGE BY SOURCE.
        client = await _RawWireClient.connect(proxy.listen_host, proxy.listen_port, dorm_db.dsn)
        try:
            await client.simple(
                f'SET search_path TO "{Dormitory.__pg_schema__}", "{Room.__pg_schema__}"'
            )
            # 1. LIKE ... ESCAPE + system column xmin (NOT NULL -> no unknown branch).
            frames1 = await client.simple(
                "SELECT code FROM dormitory "
                "WHERE name LIKE '100!%%' ESCAPE '!' AND xmin::text <> '0'"
            )
            assert not any(t == b"E" for t, _ in frames1), frames1
            # 2. Correlated EXISTS inner predicate covered live through wire proxy.
            frames2 = await client.simple(
                "SELECT d.code FROM dormitory d WHERE EXISTS "
                "(SELECT 1 FROM room r WHERE r.dormitory_id = d.dormitory_id AND r.floor > 1)"
            )
            assert not any(t == b"E" for t, _ in frames2), frames2
            # 3. MERGE ... WHEN NOT MATCHED BY SOURCE + conditional WHEN MATCHED AND ...
            frames3 = await client.simple(
                "MERGE INTO dormitory AS t "
                "USING (SELECT 'LX1'::text AS code, 'Updated'::text AS name) AS s "
                "ON t.code = s.code "
                "WHEN MATCHED AND s.name <> '' THEN UPDATE SET name = s.name "
                "WHEN NOT MATCHED BY SOURCE AND t.code = 'LX2' THEN UPDATE SET name = 'Archived'"
            )
            assert not any(t == b"E" for t, _ in frames3), frames3
            # 4. Two correlated LEFT JOIN LATERAL (WITH _lim AS (... LIMIT 1) ...) in one query.
            frames4 = await client.simple(
                "SELECT d.code, _inc_a.cnt, _inc_b.cnt "
                "FROM dormitory AS d "
                "LEFT JOIN LATERAL ("
                "  WITH _lim AS ("
                "    SELECT r.room_id FROM room AS r "
                "    WHERE r.dormitory_id = d.dormitory_id AND r.floor > 1 LIMIT 1"
                "  ) SELECT count(*) AS cnt FROM _lim"
                ") AS _inc_a ON TRUE "
                "LEFT JOIN LATERAL ("
                "  WITH _lim AS ("
                "    SELECT r.room_id FROM room AS r "
                "    WHERE r.dormitory_id = d.dormitory_id AND r.max_guests >= 4 LIMIT 1"
                "  ) SELECT count(*) AS cnt FROM _lim"
                ") AS _inc_b ON TRUE"
            )
            assert not any(t == b"E" for t, _ in frames4), frames4
        finally:
            await client.close()

        report = proxy.report()
        assert proxy.stats().probe_errors == 0
        assert report.unprobeable_queries == ()
        # Correlated LATERAL (WITH _lim ...) queries probed both inner predicates with 0 errors.
        lat_with_q = next(q for q in report.queries if "WITH _lim AS" in q.sql)
        assert any("floor" in b.sql_fragment for b in lat_with_q.branches)
        assert any("max_guests" in b.sql_fragment for b in lat_with_q.branches)
        assert lat_with_q.coverage_pct > 0.0
        # LIKE ... ESCAPE query had zero unknown branches on NOT NULL `name` & `xmin`.
        like_q = next(q for q in report.queries if "ESCAPE" in q.sql)
        assert all(b.outcome != "unknown" for b in like_q.branches)
        # Correlated EXISTS covered inner `r.floor > $1`.
        corr_q = next(q for q in report.queries if "EXISTS" in q.sql)
        assert any("floor" in b.sql_fragment for b in corr_q.branches)
        assert corr_q.coverage_pct > 0.0
        # MERGE BY SOURCE covered both clause[0]:matched and clause[1]:not_matched_by_source.
        merge_q = next(q for q in report.queries if "NOT MATCHED BY SOURCE" in q.sql)
        merge_hits = {
            b.outcome: bool((merge_q.hit_mask >> i) & 1)
            for i, b in enumerate(merge_q.branches)
            if b.kind == SqlBranchKind.MERGE_ARM
        }
        assert merge_hits["clause[0]:matched"] is True
        assert merge_hits["clause[1]:not_matched_by_source"] is True
        assert merge_hits["matched_fallthrough"] is False
        assert merge_hits["not_matched_by_source_fallthrough"] is False


async def test_pytest_wirecov_plugin_end_to_end_live(
    dorm_db: TestDB,
    tmp_path: Path,
) -> None:
    import json
    import os
    import subprocess
    import sys

    await dorm_db.all(
        pg.insert_many(
            Dormitory,
            [
                Dormitory(
                    code="WC1",
                    name="Wirecov One",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("2.00"),
                    opened_on=date(2024, 5, 1),
                ),
                Dormitory(
                    code="WC2",
                    name="Wirecov Two",
                    city="Madrid",
                    country="ES",
                    timezone="Europe/Madrid",
                    city_tax=Decimal("3.00"),
                    opened_on=date(2024, 5, 1),
                ),
            ],
        )
    )

    suite_dir = tmp_path / "wirecov_suite"
    suite_dir.mkdir()
    schema_name = Dormitory.__pg_schema__
    (suite_dir / "test_app_queries.py").write_text(
        "import os\n"
        "from collections.abc import Callable\n"
        "from contextlib import AbstractContextManager\n"
        "import pgdorm as pg\n"
        "from pgdorm_wirecov._annotate import annotate_sql\n\n"
        "async def test_via_wirecov_dsn_and_proxy(\n"
        "    wirecov_dsn: str,\n"
        "    wirecov_proxy: Callable[[str], AbstractContextManager[str]],\n"
        ") -> None:\n"
        "    assert wirecov_dsn == os.environ['DATABASE_URL']\n"
        "    # Execute annotated raw wire query through session wirecov_dsn.\n"
        f"    async with await pg.Pool.connect(wirecov_dsn, search_path={schema_name!r}) as pool:\n"
        "        from tests.test_support.dorm import Dormitory\n"
        "        rows = await pool.all(pg.select(Dormitory).where(Dormitory.country == 'PT'))\n"
        "        assert [r.code for r in rows] == ['WC1']\n"
        "    annotated = annotate_sql('SELECT 1')\n"
        "    assert '/* src:' in annotated\n"
        "    # Also exercise wirecov_proxy(upstream_dsn) dynamic wrapper.\n"
        "    with wirecov_proxy(os.environ['UPSTREAM_DSN']) as dyn_dsn:\n"
        "        assert dyn_dsn != os.environ['UPSTREAM_DSN']\n"
        f"        async with await pg.Pool.connect(dyn_dsn, search_path={schema_name!r}) as p2:\n"
        "            from tests.test_support.dorm import Dormitory\n"
        "            rows2 = await p2.all(pg.select(Dormitory).where(Dormitory.country == 'ES'))\n"
        "            assert [r.code for r in rows2] == ['WC2']\n",
        encoding="utf-8",
    )

    out_json = tmp_path / "wirecov_report.json"
    env = {
        **dict(os.environ),
        "PYTHONPATH": f"{Path.cwd()}:{Path.cwd() / 'examples'}",
        "UPSTREAM_DSN": dorm_db.dsn,
    }

    def _run_wirecov() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                str(suite_dir),
                "-p",
                "no:cacheprovider",
                "-o",
                "asyncio_mode=auto",
                "-o",
                "addopts=",
                "--wirecov",
                f"--wirecov-dsn={dorm_db.dsn}",
                f"--wirecov-report=json:{out_json}",
                "--wirecov-report=term-missing",
                "--wirecov-fail-under=50",
                "--wirecov-fail-on-probe-error",
                "--wirecov-annotate=auto",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    res = await asyncio.to_thread(_run_wirecov)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "pgdorm-wirecov SQL branch coverage" in res.stdout
    assert out_json.is_file()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["summary"]["total_branches"] > 0
    assert payload["summary"]["covered_branches"] == payload["summary"]["total_branches"]
    assert payload["summary"]["probe_error_queries"] == 0

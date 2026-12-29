"""Unit tests for `pgdorm init` scaffolding, `starter/`, and `pgdorm doctor` error handling."""

import ast
import asyncio
import importlib
import json
import struct
import tomllib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]


def _pg_msg(tag: bytes, payload: bytes) -> bytes:
    return tag + struct.pack("!i", len(payload) + 4) + payload


def _pg_handshake_frames(version: str) -> bytes:
    auth_ok = _pg_msg(b"R", struct.pack("!i", 0))
    ver_param = _pg_msg(b"S", b"server_version\x00" + version.encode() + b"\x00")
    key_data = _pg_msg(b"K", struct.pack("!ii", 1234, 5678))
    ready = _pg_msg(b"Z", b"I")
    return auth_ok + ver_param + key_data + ready


def _pg_error_frame(sqlstate: str, message: str) -> bytes:
    payload = b"SERROR\x00C" + sqlstate.encode() + b"\x00M" + message.encode() + b"\x00\x00"
    return _pg_msg(b"E", payload)


@asynccontextmanager
async def _loopback_pg_server(response_frames: bytes) -> AsyncGenerator[str]:
    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                hdr = await reader.readexactly(4)
                (length,) = struct.unpack("!i", hdr)
                body = await reader.readexactly(length - 4)
                if body == struct.pack("!i", 80_877_103):
                    writer.write(b"N")
                    await writer.drain()
                    continue
                writer.write(response_frames)
                await writer.drain()
                break
        except asyncio.IncompleteReadError, ConnectionError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        yield f"postgresql://postgres:secret@127.0.0.1:{port}/app?sslmode=disable"


async def test_pgdorm_init_scaffolds_valid_conftest_db_fixture_and_starter_parity(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = await pgdm.run_cli(["init", "--package", "savanna", "--project-dir", str(tmp_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "pgdorm[testing]" in out
    assert "pytest-asyncio" in out

    expected_py = (
        "savanna/__init__.py",
        "savanna/models.py",
        "savanna/db.py",
        "savanna/migrations/__init__.py",
        "tests/conftest.py",
        "tests/test_migrations.py",
    )
    for rel in expected_py:
        src = (tmp_path / rel).read_text(encoding="utf-8")
        ast.parse(src, filename=rel)

    pyproject = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))
    dev_deps = pyproject["dependency-groups"]["dev"]
    assert "pgdorm[testing]" in dev_deps
    assert "pytest" in dev_deps
    assert "pytest-asyncio" in dev_deps
    assert pyproject["tool"]["pytest"]["ini_options"]["asyncio_mode"] == "auto"

    conftest_src = (tmp_path / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert "globals().update(make_db_fixtures(SCHEMA))" in conftest_src

    test_src = (tmp_path / "tests" / "test_migrations.py").read_text(encoding="utf-8")
    assert "def test_migrations_upgrade_cleanly(db: pgd.Pool)" in test_src
    assert "await APP.upgrade(db)" in test_src
    assert "await APP.check_drift(db)" in test_src
    assert "pg_db" not in test_src

    init_mod = importlib.import_module("pgdorm.migrate._cli._init")
    # Re-running scaffold_project without overwrite skips existing files; overwrite=True rewrites.
    assert init_mod.scaffold_project("savanna", tmp_path) == []
    assert len(init_mod.scaffold_project("savanna", tmp_path, overwrite=True)) == 7
    unpinned = init_mod.render_project_files("savanna", min_pgdorm_version="")
    assert 'dependencies = ["pgdorm"]' in unpinned[Path("pyproject.toml")]

    expected_starter = init_mod.render_project_files("dorm")
    starter = REPO_ROOT / "starter"
    actual_starter = {
        p.relative_to(starter)
        for p in starter.rglob("*")
        if p.is_file()
        and not any(
            part.startswith(".") or part == "__pycache__" for part in p.relative_to(starter).parts
        )
    }
    assert actual_starter == set(expected_starter)
    for rel_path, expected_content in expected_starter.items():
        actual_content = (starter / rel_path).read_text(encoding="utf-8")
        assert actual_content == expected_content, (
            f"starter/{rel_path} drifted from pgdorm init template; "
            "run tools/sync.py --starter-only"
        )
        if rel_path.suffix == ".py":
            ast.parse(actual_content, filename=f"starter/{rel_path}")

    starter_pyproject = tomllib.loads((starter / "pyproject.toml").read_text(encoding="utf-8"))
    assert f"pgdorm>={pgd.__version__}" in starter_pyproject["project"]["dependencies"]
    assert "pgdorm[testing]" in starter_pyproject["dependency-groups"]["dev"]

    qs_doc = (REPO_ROOT / "docs" / "guide" / "migrations-quickstart.md").read_text(encoding="utf-8")
    assert f"https://gitlab.com/wergstatt/pgdorm/-/tree/v{pgd.__version__}/starter" in qs_doc
    assert "/-/tree/main/starter" not in qs_doc


async def test_doctor_cli_and_wire_errors_for_pg17_shutdown_and_connection_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with _loopback_pg_server(_pg_handshake_frames("17.4")) as dsn:
        with pytest.raises(pgd.errors.PostgresError, match=r"PostgreSQL 17\.4") as exc_info:
            await pgd.Pool.connect(dsn, max_size=1)
        assert isinstance(exc_info.value, RuntimeError)
        assert "postgres:19-alpine" in str(exc_info.value)

        rc_text = await pgdm.run_cli(["doctor", "--dsn", dsn])
        assert rc_text == 1
        captured = capsys.readouterr()
        assert "[FAIL] server_version" in captured.out
        assert "PostgreSQL 17.4" in captured.out
        assert "postgres:19-alpine" in captured.out
        assert captured.err == ""

        rc_json = await pgdm.run_cli(["doctor", "--dsn", dsn, "--json"])
        assert rc_json == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["server_version"] == "17.4"
        assert payload["server_version_num"] == 170_004
        assert payload["checks"][0]["name"] == "server_version"
        assert payload["checks"][0]["status"] == "fail"

    for sqlstate, msg in (
        ("57P02", "terminating connection because of crash of another server process"),
        ("57P03", "the database system is starting up"),
    ):
        async with _loopback_pg_server(_pg_error_frame(sqlstate, msg)) as dsn:
            with pytest.raises(pgd.errors.AdminShutdownError) as exc_info:
                await pgd.Pool.connect(dsn, max_size=1)
            assert exc_info.value.sqlstate == sqlstate

    bad_dsn = "postgresql://postgres:secret@127.0.0.1:5432/app?pgbouncer=true"
    rc_bad = await pgdm.run_cli(["doctor", "--dsn", bad_dsn])
    assert rc_bad == 1
    out_bad = capsys.readouterr().out
    assert "[FAIL] connection" in out_bad
    assert "PoolMode.TRANSACTION" in out_bad

    rc_bad_json = await pgdm.run_cli(["doctor", "--dsn", bad_dsn, "--json"])
    assert rc_bad_json == 1
    payload_bad = json.loads(capsys.readouterr().out)
    assert payload_bad["ok"] is False
    assert payload_bad["server_version"] == "unknown"
    assert payload_bad["server_version_num"] == 0
    assert payload_bad["checks"][0]["name"] == "connection"
    assert payload_bad["checks"][0]["status"] == "fail"

    # Server handshake omitting BackendKeyData causes pooler_mode check to report SKIP.
    no_key_frames = (
        _pg_msg(b"R", struct.pack("!i", 0))
        + _pg_msg(b"S", b"server_version\x0019.0\x00")
        + _pg_msg(b"Z", b"I")
    )
    probe_pooler = importlib.import_module("pgdorm.runtime._pool._doctor")._probe_pooler_mode
    async with _loopback_pg_server(no_key_frames) as no_key_dsn:
        pool_no_key = await pgd.Pool.connect(no_key_dsn, max_size=1)
        try:
            chk = await probe_pooler(pool_no_key)
            assert chk.name == "pooler_mode"
            assert chk.status is pgd.enums.CheckStatus.SKIP
        finally:
            await pool_no_key.close()

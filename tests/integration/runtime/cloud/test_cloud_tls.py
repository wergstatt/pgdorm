import asyncio
import base64
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

import pgdorm as pgd
from pgdorm.testing import PgContainerInfo


def _openssl(args: list[str], cwd: Path) -> None:
    subprocess.run(
        ["openssl", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def _generate_ephemeral_pki(cert_dir: Path) -> dict[str, Path]:
    """Generate a self-signed CA, server cert (SAN localhost/127.0.0.1), client cert, wrong CA."""
    ext_cfg = cert_dir / "server_ext.cnf"
    ext_cfg.write_text(
        "[req]\n"
        "distinguished_name=dn\n"
        "[dn]\n"
        "[v3_server]\n"
        "subjectAltName=DNS:localhost,DNS:docker,IP:127.0.0.1\n"
        "extendedKeyUsage=serverAuth\n"
        "[v3_client]\n"
        "extendedKeyUsage=clientAuth\n",
        encoding="utf-8",
    )

    now = datetime.now(UTC)
    validity = [
        "-not_before",
        (now - timedelta(minutes=5)).strftime("%Y%m%d%H%M%SZ"),
        "-not_after",
        (now + timedelta(days=1)).strftime("%Y%m%d%H%M%SZ"),
    ]

    # 1. Primary CA
    _openssl(
        [
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            "ca.key",
            "-out",
            "ca.crt",
            *validity,
            "-subj",
            "/CN=pgdorm-test-ca",
        ],
        cert_dir,
    )
    # 2. Server cert signed by CA with SAN for localhost + 127.0.0.1
    _openssl(
        [
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            "server.key",
            "-out",
            "server.csr",
            "-subj",
            "/CN=localhost",
        ],
        cert_dir,
    )
    _openssl(
        [
            "x509",
            "-req",
            "-in",
            "server.csr",
            "-CA",
            "ca.crt",
            "-CAkey",
            "ca.key",
            "-CAcreateserial",
            "-out",
            "server.crt",
            *validity,
            "-extfile",
            str(ext_cfg),
            "-extensions",
            "v3_server",
        ],
        cert_dir,
    )
    # 3. Client cert (CN=mtls_user) signed by CA
    _openssl(
        [
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            "client.key",
            "-out",
            "client.csr",
            "-subj",
            "/CN=mtls_user",
        ],
        cert_dir,
    )
    _openssl(
        [
            "x509",
            "-req",
            "-in",
            "client.csr",
            "-CA",
            "ca.crt",
            "-CAkey",
            "ca.key",
            "-CAcreateserial",
            "-out",
            "client.crt",
            *validity,
            "-extfile",
            str(ext_cfg),
            "-extensions",
            "v3_client",
        ],
        cert_dir,
    )
    # 4. Unrelated CA for negative verify-full test
    _openssl(
        [
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            "wrong_ca.key",
            "-out",
            "wrong_ca.crt",
            *validity,
            "-subj",
            "/CN=pgdorm-wrong-ca",
        ],
        cert_dir,
    )
    return {
        "ca": cert_dir / "ca.crt",
        "server_crt": cert_dir / "server.crt",
        "server_key": cert_dir / "server.key",
        "client_crt": cert_dir / "client.crt",
        "client_key": cert_dir / "client.key",
        "wrong_ca": cert_dir / "wrong_ca.crt",
    }


def _b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


@pytest.mark.requires_docker
@pytest.mark.pool_mode("direct")
async def test_live_tls_alpn_scram_plus_mtls_options_and_password_rotation(
    tmp_path: Path,
    pg_info: PgContainerInfo,
) -> None:
    _ = pg_info
    pki = _generate_ephemeral_pki(tmp_path)
    pg_hba = (
        "local all all trust\n"
        "hostssl all mtls_user all scram-sha-256 clientcert=verify-ca\n"
        "hostssl all all all scram-sha-256\n"
        "hostnossl all all all reject\n"
    )
    boot_script = (
        "mkdir -p /tmp/pgssl && "
        'echo "$CA_B64" | base64 -d > /tmp/pgssl/ca.crt && '
        'echo "$SRV_CRT_B64" | base64 -d > /tmp/pgssl/server.crt && '
        'echo "$SRV_KEY_B64" | base64 -d > /tmp/pgssl/server.key && '
        'echo "$HBA_B64" | base64 -d > /tmp/pgssl/pg_hba.conf && '
        "chown postgres:postgres /tmp/pgssl/* && "
        "chmod 600 /tmp/pgssl/server.key && "
        "exec docker-entrypoint.sh postgres "
        "-c ssl=on "
        "-c ssl_cert_file=/tmp/pgssl/server.crt "
        "-c ssl_key_file=/tmp/pgssl/server.key "
        "-c ssl_ca_file=/tmp/pgssl/ca.crt "
        "-c hba_file=/tmp/pgssl/pg_hba.conf"
    )

    container = (
        DockerContainer("postgres:18-alpine")
        .with_exposed_ports(5432)
        .with_env("POSTGRES_USER", "postgres")
        .with_env("POSTGRES_PASSWORD", "tls_init_pw")
        .with_env("POSTGRES_DB", "pgdorm_tls")
        .with_env("POSTGRES_INITDB_ARGS", "--auth-host=scram-sha-256")
        .with_env("CA_B64", _b64(pki["ca"]))
        .with_env("SRV_CRT_B64", _b64(pki["server_crt"]))
        .with_env("SRV_KEY_B64", _b64(pki["server_key"]))
        .with_env("HBA_B64", base64.b64encode(pg_hba.encode("utf-8")).decode("ascii"))
        .with_command(["sh", "-c", boot_script])
        .waiting_for(
            LogMessageWaitStrategy("database system is ready to accept connections", times=2)
        )
    )
    container.start()
    try:
        # `testcontainers==4.15.0` ignores `times=2`, so wait until both temp `initdb`
        # and the final TLS server emit ready-to-accept-connections before running psql.
        deadline = time.monotonic() + 30.0
        rc, out = 1, b""
        while time.monotonic() < deadline:
            ready_count = b"\n".join(container.get_logs()).count(
                b"database system is ready to accept connections"
            )
            if ready_count >= 2:
                rc, out = container.exec(
                    [
                        "psql",
                        "-U",
                        "postgres",
                        "-d",
                        "pgdorm_tls",
                        "-v",
                        "ON_ERROR_STOP=1",
                        "-c",
                        "CREATE ROLE mtls_user LOGIN PASSWORD 'mtls_secret'; "
                        "CREATE ROLE token_user LOGIN PASSWORD 'token_v1';",
                    ]
                )
                if rc == 0:
                    break
            await asyncio.sleep(0.2)
        assert rc == 0, out.decode()

        host = container.get_container_host_ip()
        port = int(container.get_exposed_port(5432))
        verify_host = "localhost" if host in ("localhost", "127.0.0.1") else host
        base = f"postgresql://postgres:tls_init_pw@{host}:{port}/pgdorm_tls"
        localhost_base = f"postgresql://postgres:tls_init_pw@{verify_host}:{port}/pgdorm_tls"

        # 1. Default sslmode=prefer auto-upgrades to TLS + SCRAM-SHA-256-PLUS
        async with await pgd.Pool.connect(base, max_size=2) as pool:
            assert pool.tls_active is True
            assert pool.channel_binding is True
            assert pool.server_version.startswith("18")
            assert await pool.all(pgd.select_expr(pgd.lit(1))) == [(1,)]

            # pgdorm doctor over live TLS + SCRAM-SHA-256-PLUS
            report = await pgd.doctor(pool, write_probe=True)
            assert report.ok is True
            by_name = {c.name: c for c in report.checks}
            assert by_name["transport_tls"].status == "pass"
            assert by_name["channel_binding"].status == "pass"
            assert by_name["temp_staging_and_returning"].status == "pass"
            assert by_name["schema_create_privilege"].status == "pass"

        # 2. sslmode=verify-ca & verify-full (positive + negative wrong CA + sslrootcert=system)
        async with await pgd.Pool.connect(
            f"{base}?sslmode=verify-ca&sslrootcert={pki['ca']}", max_size=1
        ) as pool:
            assert pool.tls_active is True

        async with await pgd.Pool.connect(
            f"{localhost_base}?sslmode=verify-full&sslrootcert={pki['ca']}", max_size=1
        ) as pool:
            assert pool.tls_active is True

        with pytest.raises(RuntimeError, match="TLS handshake failed"):
            await pgd.Pool.connect(
                f"{localhost_base}?sslmode=verify-full&sslrootcert={pki['wrong_ca']}",
                max_size=1,
            )

        with pytest.raises(RuntimeError, match="TLS handshake failed"):
            await pgd.Pool.connect(
                f"{localhost_base}?sslmode=verify-full&sslrootcert=system",
                max_size=1,
            )

        # 3. PG 18 direct ALPN TLS (sslnegotiation=direct) + channel_binding=require / disable
        async with await pgd.Pool.connect(
            f"{localhost_base}?sslmode=verify-full&sslrootcert={pki['ca']}"
            "&sslnegotiation=direct&channel_binding=require",
            max_size=1,
        ) as pool:
            assert pool.tls_active is True
            assert pool.channel_binding is True

        async with await pgd.Pool.connect(
            f"{base}?sslmode=require&channel_binding=disable", max_size=1
        ) as pool:
            assert pool.tls_active is True
            assert pool.channel_binding is False
            report_no_cb = await pgd.doctor(pool)
            assert {c.name: c.status for c in report_no_cb.checks}["channel_binding"] == "warn"

        # 4. mTLS (sslcert + sslkey required by pg_hba clientcert=verify-ca)
        mtls_base = f"postgresql://mtls_user:mtls_secret@{host}:{port}/pgdorm_tls"
        with pytest.raises(pgd.errors.PostgresError):
            await pgd.Pool.connect(
                f"{mtls_base}?sslmode=verify-ca&sslrootcert={pki['ca']}",
                max_size=1,
            )

        async with await pgd.Pool.connect(
            f"{mtls_base}?sslmode=verify-ca&sslrootcert={pki['ca']}"
            f"&sslcert={pki['client_crt']}&sslkey={pki['client_key']}",
            max_size=1,
        ) as mtls_pool:
            [(who,)] = await mtls_pool.all(
                pgd.select_expr(pgd.func("current_setting", "session_authorization"))
            )
            assert who == "mtls_user"

        # 5. DSN ?options= forwarding
        async with await pgd.Pool.connect(
            f"{base}?sslmode=require&options=-c%20work_mem%3D24MB", max_size=1
        ) as opt_pool:
            [(wm,)] = await opt_pool.all(pgd.select_expr(pgd.func("current_setting", "work_mem")))
            assert wm == "24MB"

        # 6. password= static string, sync callable, and async IAM-style token rotation
        no_pw_dsn = f"postgresql://token_user@{host}:{port}/pgdorm_tls?sslmode=require"

        with pytest.raises(TypeError, match="password must be"):
            await pgd.Pool.connect(no_pw_dsn, config=pgd.PoolConfig(password=cast(Any, 123)))

        async with await pgd.Pool.connect(
            no_pw_dsn, max_size=1, config=pgd.PoolConfig(password="token_v1")
        ) as p_str:
            assert await p_str.all(pgd.select_expr(pgd.lit(1))) == [(1,)]

        sync_calls = 0

        def sync_token() -> str:
            nonlocal sync_calls
            sync_calls += 1
            return "token_v1"

        async with await pgd.Pool.connect(
            no_pw_dsn, max_size=1, config=pgd.PoolConfig(password=sync_token)
        ) as p_sync:
            assert sync_calls == 1
            assert await p_sync.all(pgd.select_expr(pgd.lit(2))) == [(2,)]

        current_token = "token_v1"
        async_calls = 0

        async def async_iam_token() -> str:
            nonlocal async_calls
            await asyncio.sleep(0)
            async_calls += 1
            return current_token

        async with await pgd.Pool.connect(
            no_pw_dsn,
            max_size=1,
            config=pgd.PoolConfig(max_lifetime=0.05, password=async_iam_token),
        ) as p_rot:
            assert async_calls == 1
            assert await p_rot.all(pgd.select_expr(pgd.lit(10))) == [(10,)]

            # Rotate DB role password and update token provider
            rc, out = container.exec(
                [
                    "psql",
                    "-U",
                    "postgres",
                    "-d",
                    "pgdorm_tls",
                    "-c",
                    "ALTER ROLE token_user PASSWORD 'token_v2';",
                ]
            )
            assert rc == 0, out.decode()
            current_token = "token_v2"
            await asyncio.sleep(0.08)

            # Expired connection is recycled and authenticates seamlessly with rotated token_v2
            assert await p_rot.all(pgd.select_expr(pgd.lit(20))) == [(20,)]
            assert async_calls >= 2
    finally:
        container.stop()


@pytest.mark.pool_mode("direct")
async def test_connect_timeout_and_multihost_failover(pg_info: PgContainerInfo) -> None:
    stalled: list[asyncio.StreamWriter] = []

    async def stall_handler(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        stalled.append(writer)
        await asyncio.sleep(30)

    server = await asyncio.start_server(stall_handler, "127.0.0.1", 0)
    sock = server.sockets[0]
    stall_port = int(sock.getsockname()[1])
    try:
        # Single stalled host fails fast with TimeoutError at connect_timeout=1
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            await pgd.Pool.connect(
                f"postgresql://postgres:pw@127.0.0.1:{stall_port}/pgdorm?connect_timeout=1",
                max_size=1,
            )
        assert time.monotonic() - t0 < 5.0

        # Multi-host DSN fails over cleanly from stalled host #1 to healthy host #2 (works for both
        # local clusters and external `--dsn` targets).
        if pg_info.is_external:
            parsed = urlsplit(pg_info.dsn)
            target_host = parsed.hostname or pg_info.host
            target_port = parsed.port or pg_info.port or 5432
            target_db = parsed.path.lstrip("/") or pg_info.database
            creds = parsed.netloc.rsplit("@", 1)[0] if "@" in parsed.netloc else ""
            auth_prefix = f"{creds}@" if creds else ""
            q_pairs = [(k, v) for k, v in parse_qsl(parsed.query) if k != "connect_timeout"]
            q_pairs.append(("connect_timeout", "1"))
            query_str = urlencode(q_pairs)
            failover_dsn = (
                f"postgresql://{auth_prefix}127.0.0.1:{stall_port},"
                f"{target_host}:{target_port}/{target_db}?{query_str}"
            )
        else:
            failover_dsn = (
                f"postgresql://{pg_info.user}:{pg_info.password}"
                f"@127.0.0.1:{stall_port},{pg_info.host}:{pg_info.port}/{pg_info.database}"
                "?connect_timeout=1"
            )
        async with await pgd.Pool.connect(
            failover_dsn, max_size=1, pool_mode=pg_info.pool_mode
        ) as pool:
            assert await pool.all(pgd.select_expr(pgd.lit(99))) == [(99,)]
    finally:
        for w in stalled:
            w.close()
        server.close()
        await server.wait_closed()

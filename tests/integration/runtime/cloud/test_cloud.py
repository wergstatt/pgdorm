import asyncio
import base64
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

import pgdorm as pg
from pgdorm.testing import PG18_IMAGE, PgContainerInfo, TestDB, postgres_container
from tests.test_support.dorm import (
    Guest,
    LoyaltyTierType,
    Species,
    SpeciesType,
    StageGuestFeed,
)
from tests.test_support.factories import ensure_desk_unaccent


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
        async with await pg.Pool.connect(base, max_size=2) as pool:
            assert pool.tls_active is True
            assert pool.channel_binding is True
            assert pool.server_version.startswith("18")
            assert await pool.all(pg.select_expr(pg.lit(1))) == [(1,)]

            # pgdorm doctor over live TLS + SCRAM-SHA-256-PLUS
            report = await pg.doctor(pool, write_probe=True)
            assert report.ok is True
            by_name = {c.name: c for c in report.checks}
            assert by_name["transport_tls"].status == "pass"
            assert by_name["channel_binding"].status == "pass"
            assert by_name["temp_staging_and_returning"].status == "pass"
            assert by_name["schema_create_privilege"].status == "pass"

        # 2. sslmode=verify-ca & verify-full (positive + negative wrong CA + sslrootcert=system)
        async with await pg.Pool.connect(
            f"{base}?sslmode=verify-ca&sslrootcert={pki['ca']}", max_size=1
        ) as pool:
            assert pool.tls_active is True

        async with await pg.Pool.connect(
            f"{localhost_base}?sslmode=verify-full&sslrootcert={pki['ca']}", max_size=1
        ) as pool:
            assert pool.tls_active is True

        with pytest.raises(RuntimeError, match="TLS handshake failed"):
            await pg.Pool.connect(
                f"{localhost_base}?sslmode=verify-full&sslrootcert={pki['wrong_ca']}",
                max_size=1,
            )

        with pytest.raises(RuntimeError, match="TLS handshake failed"):
            await pg.Pool.connect(
                f"{localhost_base}?sslmode=verify-full&sslrootcert=system",
                max_size=1,
            )

        # 3. PG 18 direct ALPN TLS (sslnegotiation=direct) + channel_binding=require / disable
        async with await pg.Pool.connect(
            f"{localhost_base}?sslmode=verify-full&sslrootcert={pki['ca']}"
            "&sslnegotiation=direct&channel_binding=require",
            max_size=1,
        ) as pool:
            assert pool.tls_active is True
            assert pool.channel_binding is True

        async with await pg.Pool.connect(
            f"{base}?sslmode=require&channel_binding=disable", max_size=1
        ) as pool:
            assert pool.tls_active is True
            assert pool.channel_binding is False
            report_no_cb = await pg.doctor(pool)
            assert {c.name: c.status for c in report_no_cb.checks}["channel_binding"] == "warn"

        # 4. mTLS (sslcert + sslkey required by pg_hba clientcert=verify-ca)
        mtls_base = f"postgresql://mtls_user:mtls_secret@{host}:{port}/pgdorm_tls"
        with pytest.raises(pg.PostgresError):
            await pg.Pool.connect(
                f"{mtls_base}?sslmode=verify-ca&sslrootcert={pki['ca']}",
                max_size=1,
            )

        async with await pg.Pool.connect(
            f"{mtls_base}?sslmode=verify-ca&sslrootcert={pki['ca']}"
            f"&sslcert={pki['client_crt']}&sslkey={pki['client_key']}",
            max_size=1,
        ) as mtls_pool:
            [(who,)] = await mtls_pool.all(
                pg.select_expr(pg.func("current_setting", "session_authorization"))
            )
            assert who == "mtls_user"

        # 5. DSN ?options= forwarding
        async with await pg.Pool.connect(
            f"{base}?sslmode=require&options=-c%20work_mem%3D24MB", max_size=1
        ) as opt_pool:
            [(wm,)] = await opt_pool.all(pg.select_expr(pg.func("current_setting", "work_mem")))
            assert wm == "24MB"

        # 6. password= static string, sync callable, and async IAM-style token rotation
        no_pw_dsn = f"postgresql://token_user@{host}:{port}/pgdorm_tls?sslmode=require"

        with pytest.raises(TypeError, match="password must be"):
            await pg.Pool.connect(no_pw_dsn, password=cast(Any, 123))

        async with await pg.Pool.connect(no_pw_dsn, max_size=1, password="token_v1") as p_str:
            assert await p_str.all(pg.select_expr(pg.lit(1))) == [(1,)]

        sync_calls = 0

        def sync_token() -> str:
            nonlocal sync_calls
            sync_calls += 1
            return "token_v1"

        async with await pg.Pool.connect(no_pw_dsn, max_size=1, password=sync_token) as p_sync:
            assert sync_calls == 1
            assert await p_sync.all(pg.select_expr(pg.lit(2))) == [(2,)]

        current_token = "token_v1"
        async_calls = 0

        async def async_iam_token() -> str:
            nonlocal async_calls
            await asyncio.sleep(0)
            async_calls += 1
            return current_token

        async with await pg.Pool.connect(
            no_pw_dsn,
            max_size=1,
            max_lifetime=0.05,
            password=async_iam_token,
        ) as p_rot:
            assert async_calls == 1
            assert await p_rot.all(pg.select_expr(pg.lit(10))) == [(10,)]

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
            assert await p_rot.all(pg.select_expr(pg.lit(20))) == [(20,)]
            assert async_calls >= 2
    finally:
        container.stop()


async def test_connect_timeout_and_multihost_failover(pg_info: PgContainerInfo) -> None:
    if pg_info.is_external:
        pytest.skip("Uses raw host/port failover against local TCP stall socket")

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
            await pg.Pool.connect(
                f"postgresql://postgres:pw@127.0.0.1:{stall_port}/pgdorm?connect_timeout=1",
                max_size=1,
            )
        assert time.monotonic() - t0 < 5.0

        # Multi-host DSN fails over cleanly from stalled host #1 to healthy host #2
        failover_dsn = (
            f"postgresql://{pg_info.user}:{pg_info.password}"
            f"@127.0.0.1:{stall_port},{pg_info.host}:{pg_info.port}/{pg_info.database}"
            "?connect_timeout=1"
        )
        async with await pg.Pool.connect(
            failover_dsn, max_size=1, pool_mode=pg_info.pool_mode
        ) as pool:
            assert await pool.all(pg.select_expr(pg.lit(99))) == [(99,)]
    finally:
        for w in stalled:
            w.close()
        server.close()
        await server.wait_closed()


async def test_pgbouncer_zero_prepared_statements_proxy(pg_info: PgContainerInfo) -> None:
    if pg_info.is_external:
        pytest.skip("Spins up a local PgBouncer (MAX_PREPARED_STATEMENTS=0) stack")

    network = Network()
    network.create()
    pg_box = postgres_container().with_network(network).with_network_aliases("pg0")
    bouncer = (
        DockerContainer("edoburu/pgbouncer:latest")
        .with_network(network)
        .with_exposed_ports(5432)
        .with_env("DB_HOST", "pg0")
        .with_env("DB_PORT", "5432")
        .with_env("DB_USER", "postgres")
        .with_env("DB_PASSWORD", "pgdorm_test_password")
        .with_env("DB_NAME", "pgdorm")
        .with_env("AUTH_TYPE", "scram-sha-256")
        .with_env("POOL_MODE", "transaction")
        .with_env("DEFAULT_POOL_SIZE", "4")
        .with_env("MAX_PREPARED_STATEMENTS", "0")
        .waiting_for(LogMessageWaitStrategy("process up"))
    )
    try:
        with pg_box as started_pg:
            assert started_pg.get_connection_url().startswith(
                "postgresql://postgres:pgdorm_test_password@"
            )
            bouncer.start()
            try:
                dsn = (
                    f"postgresql://postgres:pgdorm_test_password@"
                    f"{bouncer.get_container_host_ip()}:{bouncer.get_exposed_port(5432)}/pgdorm"
                )
                async with await pg.Pool.connect(
                    dsn,
                    max_size=4,
                    pool_mode=pg.enums.PoolMode.TRANSACTION,
                    prepared_statements=False,
                ) as pool:
                    report = await pg.doctor(pool, write_probe=True)
                    assert report.ok is True
                    assert "prepared_statements=False" in report.recommended_connect_snippet
                    assert (
                        "pool_mode=pg.enums.PoolMode.TRANSACTION"
                        in report.recommended_connect_snippet
                    )

                    await ensure_desk_unaccent(pool)
                    await pool.create_all(SpeciesType, LoyaltyTierType, Guest)
                    async with (
                        pool.trace() as tr,
                        pool.transaction() as tx,
                        tx.pipeline(commit=True) as pipe,
                    ):
                        pipe.stage(
                            StageGuestFeed,
                            [
                                StageGuestFeed(
                                    email="acme@dorm.test",
                                    first_name="Acme",
                                    last_name="Tusks",
                                    species_type_id=Species.SAVANNA,
                                    peanut_points=50,
                                )
                            ],
                            analyze=False,
                        )
                        h = pipe.add(
                            pg.merge(Guest)
                            .using(StageGuestFeed)
                            .on(Guest.email)
                            .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
                            .when_not_matched_insert(
                                email=StageGuestFeed.email,
                                first_name=StageGuestFeed.first_name,
                                last_name=StageGuestFeed.last_name,
                                species_type_id=StageGuestFeed.species_type_id,
                                peanut_points=StageGuestFeed.peanut_points,
                                preferences=StageGuestFeed.preferences,
                            )
                            .returning(pg.merge_action(), Guest.email, Guest.peanut_points)
                        )
                    assert tr.rtts == 1
                    assert h.all() == [("INSERT", "acme@dorm.test", 50)]
            finally:
                bouncer.stop()
    finally:
        network.remove()


@pytest.mark.cloud_smoke
async def test_cloud_conformance_smoke(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Portable PG 18+ conformance smoke suite — runs locally AND against any `--dsn`."""
    await ensure_desk_unaccent(pg_db)
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest)

    inserted = await pg_db.all(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="alpha@dorm.test",
                    first_name="Alpha",
                    last_name="One",
                    peanut_points=100,
                ),
                Guest(
                    email="beta@dorm.test",
                    first_name="Beta",
                    last_name="Two",
                    peanut_points=250,
                ),
            ],
        ).returning(Guest)
    )
    assert len(inserted) == 2
    assert all(row.public_id.version == 7 for row in inserted)

    # 1-RTT transaction pipeline with RLS local_settings + PG 18 RETURNING OLD/NEW
    async with (
        pg_db.trace() as tr,
        pg_db.transaction(local_settings={"app.tenant": "alpha"}) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_rls = pipe.add(pg.select_expr(pg.func("current_setting", "app.tenant", True)))
        h_upd = pipe.add(
            pg.update(Guest)
            .set(peanut_points=Guest.peanut_points + 50)
            .where(Guest.email == "alpha@dorm.test")
            .returning(pg.old(Guest.peanut_points), pg.new(Guest.peanut_points))
            .tag("cloud.topup_credits")
        )
    assert tr.rtts == 1
    assert h_rls.one() == ("alpha",)
    assert h_upd.one() == (100, 150)

    # Transaction-pooler-safe ON COMMIT DROP staging + MERGE in 1 RTT
    merge_stmt = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
        .when_not_matched_insert(
            email=StageGuestFeed.email,
            first_name=StageGuestFeed.first_name,
            last_name=StageGuestFeed.last_name,
            species_type_id=StageGuestFeed.species_type_id,
            peanut_points=StageGuestFeed.peanut_points,
            preferences=StageGuestFeed.preferences,
        )
        .returning(pg.merge_action(), Guest.email, Guest.peanut_points)
        .tag("cloud.merge_credits")
    )
    async with (
        pg_db.trace() as tr_m,
        pg_db.transaction() as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.stage(
            StageGuestFeed,
            [
                StageGuestFeed(
                    email="alpha@dorm.test",
                    first_name="Alpha",
                    last_name="One",
                    species_type_id=Species.SAVANNA,
                    peanut_points=175,
                ),
                StageGuestFeed(
                    email="gamma@dorm.test",
                    first_name="Gamma",
                    last_name="Three",
                    species_type_id=Species.FOREST,
                    peanut_points=500,
                ),
            ],
            analyze=False,
        )
        h_m = pipe.add(merge_stmt)
    assert tr_m.rtts == 1
    assert sorted(h_m.all()) == [
        ("INSERT", "gamma@dorm.test", 500),
        ("UPDATE", "alpha@dorm.test", 175),
    ]

    q_lookup = pg.select(Guest).where(Guest.email == "alpha@dorm.test").tag("cloud.tenant_by_slug")
    assert (await pg_db.one(q_lookup)).peanut_points == 175

    report = await pg.doctor(pg_db, write_probe=True)
    assert report.ok is True

    if pg_info.major_version >= 18 and not pg_info.is_external:
        from pgdorm.migrate import snapshot_from_tables

        plan_lookup = await pg_db.explain(q_lookup, disable_seqscan=True)
        email_uq = next(
            uq.name
            for uq in snapshot_from_tables(Guest, schema="desk").tables["guest"].unique_constraints
            if uq.columns == ("email",)
        )
        plan_lookup.assert_uses_index(email_uq)


def test_postgres_container_defaults_and_overrides(pg_info: PgContainerInfo) -> None:
    if pg_info.is_external:
        pytest.skip("Constructs local Docker testcontainers configurations")

    default_ctr = postgres_container()
    assert default_ctr.image == PG18_IMAGE
    assert default_ctr.username == "postgres"
    assert default_ctr.password == "pgdorm_test_password"
    assert default_ctr.dbname == "pgdorm"
    assert default_ctr.driver == ""

    custom_ctr = postgres_container(
        image="postgres:19-alpine",
        password="secret",
        dbname="app",
        command="postgres -c shared_preload_libraries=pg_stat_statements",
    )
    assert custom_ctr.image == "postgres:19-alpine"
    assert custom_ctr.password == "secret"
    assert custom_ctr.dbname == "app"
    assert custom_ctr._command == "postgres -c shared_preload_libraries=pg_stat_statements"

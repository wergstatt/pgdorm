import asyncio
import json
import os
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from filelock import FileLock
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

import pgdorm as pgd
from pgdorm.testing import (
    BOOTSTRAP_SQL,
    PG18_IMAGE,
    PgContainerInfo,
    TestDB,
    is_docker_available,
    make_syrupy_extension,
    postgres_container,
    start_local_postgres,
)
from tests.test_support import hermetic

pytest_plugins = ["tests.test_support.fixtures"]

_PgdormSnapshotExt = make_syrupy_extension()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--pg",
        action="store",
        default="19",
        help="Comma-separated PostgreSQL major versions to test against (e.g. '19' or '18,19').",
    )
    parser.addoption(
        "--pgbouncer",
        action="store_true",
        default=False,
        help="Route tests through a PgBouncer container (pool_mode=transaction, SCRAM-SHA-256).",
    )
    parser.addoption(
        "--dsn",
        action="store",
        default=None,
        help="Run tests against an external PostgreSQL 18+ DSN instead of starting local PG.",
    )
    parser.addoption(
        "--pool-mode",
        action="store",
        choices=("direct", "transaction"),
        default="direct",
        help="Pool mode when using --dsn (use 'transaction' for cloud poolers).",
    )
    parser.addoption(
        "--pg-image",
        action="store",
        default=None,
        help="Override Docker image for PostgreSQL (e.g. 'timescale/timescaledb:latest-pg18').",
    )
    parser.addoption(
        "--update-readmes",
        action="store_true",
        default=False,
        help="Regenerate the tests/README.md test-suite map.",
    )
    parser.addoption(
        "--check-readmes",
        action="store_true",
        default=False,
        help="Fail if tests/README.md has drifted from the live test suite.",
    )
    parser.addoption(
        "--update-examples",
        action="store_true",
        default=False,
        help="Refresh inline `# =>` expectations in examples/*.py from live PostgreSQL output.",
    )
    parser.addoption(
        "--update-onboarding",
        action="store_true",
        default=False,
        help=(
            "Refresh `__captured__/` live onboarding snapshots "
            "(audit.json, scaffold.py.txt, plan.sql)."
        ),
    )


def _resolve_external_dsn(config: pytest.Config) -> str | None:
    cli_dsn = config.getoption("--dsn")
    if cli_dsn:
        return str(cli_dsn)
    if bool(config.getoption("--pgbouncer")):
        return os.environ.get("PGDORM_PGBOUNCER_DSN") or None
    return os.environ.get("PGDORM_TEST_DSN") or None


def _get_fresh_container_flag(config: pytest.Config) -> bool:
    try:
        return bool(config.getoption("--pgdorm-fresh-container"))
    except ValueError, AttributeError:
        return False


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "pg_version" in metafunc.fixturenames:
        raw = str(metafunc.config.getoption("--pg"))
        versions = [int(v.strip()) for v in raw.split(",") if v.strip()]
        if _resolve_external_dsn(metafunc.config):
            versions = versions[:1] or [18]
        metafunc.parametrize(
            "pg_version", versions, scope="session", ids=[f"pg{v}" for v in versions]
        )


def _effective_pool_mode(config: pytest.Config) -> str:
    if bool(config.getoption("--pgbouncer")):
        return "transaction"
    if _resolve_external_dsn(config) and str(config.getoption("--pool-mode")) == "transaction":
        return "transaction"
    return "direct"


def _item_pg_version(item: pytest.Item, default_pg: int) -> int:
    callspec = getattr(item, "callspec", None)
    params = getattr(callspec, "params", None)
    if isinstance(params, dict) and "pg_version" in params:
        return int(params["pg_version"])
    return default_pg


def _should_deselect(
    item: pytest.Item,
    *,
    actual_mode: str,
    default_pg: int,
    has_external_dsn: bool,
    docker_ok: bool | None,
    skip_example_hygiene: bool,
) -> tuple[bool, bool | None]:
    if (
        skip_example_hygiene
        and item.name == "test_examples_loc_prefixes_imports_and_docs_directives"
    ):
        return True, docker_ok
    if (pg_mark := item.get_closest_marker("pg")) is not None:
        from tests.test_support.fixtures import matches_pg_version

        pg_ver = _item_pg_version(item, default_pg)
        if not matches_pg_version(pg_ver, str(pg_mark.args[0])):
            return True, docker_ok
    if (pool_mark := item.get_closest_marker("pool_mode")) is not None and actual_mode != str(
        pool_mark.args[0]
    ):
        return True, docker_ok
    if item.get_closest_marker("requires_docker") is not None:
        if has_external_dsn:
            return True, docker_ok
        if docker_ok is None:
            docker_ok = is_docker_available()
        if not docker_ok:
            return True, docker_ok
    return False, docker_ok


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Deselect tests whose declarative capability markers do not match the active target."""
    actual_mode = _effective_pool_mode(config)
    raw_pg = str(config.getoption("--pg"))
    default_pg = int(raw_pg.split(",", maxsplit=1)[0].strip() or "19")
    has_external = _resolve_external_dsn(config) is not None
    skip_hygiene = bool(os.environ.get("PGDORM_COMPAT_EXAMPLES_DIR")) or bool(
        config.getoption("--update-examples")
    )
    docker_ok: bool | None = None
    kept: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for item in items:
        drop, docker_ok = _should_deselect(
            item,
            actual_mode=actual_mode,
            default_pg=default_pg,
            has_external_dsn=has_external,
            docker_ok=docker_ok,
            skip_example_hygiene=skip_hygiene,
        )
        if drop:
            deselected.append(item)
        else:
            kept.append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = kept


def _bootstrap_ephemeral_container(
    container: Any, pg_version: int, network: Network | None
) -> None:
    code, output = container.exec(
        [
            "psql",
            "-U",
            "postgres",
            "-d",
            "pgdorm",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            BOOTSTRAP_SQL,
        ]
    )
    if code != 0:
        container.stop()
        if network is not None:
            network.remove()
        raise RuntimeError(f"Failed to bootstrap PG {pg_version}: {output.decode()}")
    t_code, t_out = container.exec(
        [
            "psql",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "CREATE DATABASE pgdorm_template TEMPLATE pgdorm STRATEGY = FILE_COPY;",
        ]
    )
    if t_code != 0:
        container.stop()
        if network is not None:
            network.remove()
        raise RuntimeError(f"Failed to bootstrap pgdorm_template: {t_out.decode()}")


def _start_pg_container(
    pg_version: int,
    *,
    use_pgbouncer: bool,
    image_override: str | None = None,
    fresh_container: bool = False,
) -> tuple[Callable[[], None], PgContainerInfo]:
    if not use_pgbouncer and image_override is None:
        return start_local_postgres(
            pg_version,
            fresh_container=fresh_container,
            bootstrap_sql=BOOTSTRAP_SQL,
        )

    network: Network | None = None
    bouncer: DockerContainer | None = None
    image = image_override or (PG18_IMAGE if pg_version == 18 else f"postgres:{pg_version}-alpine")
    container: Any = postgres_container(
        image=image,
        command=(
            "postgres -c shared_preload_libraries=pg_stat_statements "
            "-c pg_stat_statements.track=all "
            "-c pg_stat_statements.max=20000 "
            "-c fsync=off -c synchronous_commit=off -c full_page_writes=off"
        ),
    )

    if use_pgbouncer:
        network = Network()
        network.create()
        container = container.with_network(network).with_network_aliases("pg")

    container.start()
    _bootstrap_ephemeral_container(container, pg_version, network)
    pg_container_id = str(container.get_wrapped_container().id)

    if use_pgbouncer:
        assert network is not None
        bouncer = (
            DockerContainer("edoburu/pgbouncer:latest")
            .with_network(network)
            .with_exposed_ports(5432)
            .with_env("DB_HOST", "pg")
            .with_env("DB_PORT", "5432")
            .with_env("DB_USER", "postgres")
            .with_env("DB_PASSWORD", "pgdorm_test_password")
            .with_env("DB_NAME", "*")
            .with_env("AUTH_TYPE", "scram-sha-256")
            .with_env("POOL_MODE", "transaction")
            .with_env("DEFAULT_POOL_SIZE", "4")
            .with_env("MAX_CLIENT_CONN", "100")
            .with_env("MAX_PREPARED_STATEMENTS", "100")
            .waiting_for(LogMessageWaitStrategy("process up"))
        )
        bouncer.start()
        direct_host = container.get_container_host_ip()
        direct_port = int(container.get_exposed_port(5432))
        info = PgContainerInfo(
            major_version=pg_version,
            host=bouncer.get_container_host_ip(),
            port=int(bouncer.get_exposed_port(5432)),
            user="postgres",
            password="pgdorm_test_password",
            database="pgdorm",
            pgbouncer=True,
            container_id=pg_container_id,
            admin_dsn=(
                f"postgresql://postgres:pgdorm_test_password@{direct_host}:{direct_port}/postgres"
            ),
        )
    else:
        info = PgContainerInfo(
            major_version=pg_version,
            host=container.get_container_host_ip(),
            port=int(container.get_exposed_port(5432)),
            user="postgres",
            password="pgdorm_test_password",
            database="pgdorm",
            pgbouncer=False,
            container_id=pg_container_id,
        )

    def _stop() -> None:
        if bouncer is not None:
            bouncer.stop()
        container.stop()
        if network is not None:
            network.remove()

    return _stop, info


async def _probe_external_major(dsn: str, pool_mode: pgd.enums.PoolMode) -> int:
    async with await pgd.Pool.connect(dsn, max_size=1, pool_mode=pool_mode) as pool:
        return pool.server_version_num // 10_000


@pytest.fixture(scope="session")
def pg_info(
    pg_version: int,
    tmp_path_factory: pytest.TempPathFactory,
    request: pytest.FixtureRequest,
) -> Iterator[PgContainerInfo]:
    """Start ONE PG (+ optional PgBouncer) provider per major version, or reuse `--dsn`."""
    external_dsn = _resolve_external_dsn(request.config)
    if external_dsn:
        pool_mode = pgd.enums.PoolMode(_effective_pool_mode(request.config))
        major = asyncio.run(_probe_external_major(external_dsn, pool_mode))
        parsed = urlsplit(external_dsn)
        yield PgContainerInfo(
            major_version=major,
            host=parsed.hostname or "",
            port=parsed.port or 5432,
            user=parsed.username or "postgres",
            password=parsed.password or "",
            database=parsed.path.lstrip("/") or "pgdorm",
            pgbouncer=(pool_mode is pgd.enums.PoolMode.TRANSACTION),
            container_id=os.environ.get("PGDORM_TEST_CONTAINER_ID") or None,
            dsn_override=external_dsn,
            pool_mode_override=pool_mode,
            admin_dsn=os.environ.get("PGDORM_TEST_ADMIN_DSN") or None,
        )
        return

    use_pgbouncer = bool(request.config.getoption("--pgbouncer"))
    image_override = request.config.getoption("--pg-image")
    image_str = str(image_override) if image_override else None
    fresh = _get_fresh_container_flag(request.config)
    worker_id = getattr(request.config, "workerinput", {}).get("workerid", "master")
    if worker_id == "master":
        stop_fn, info = _start_pg_container(
            pg_version,
            use_pgbouncer=use_pgbouncer,
            image_override=image_str,
            fresh_container=fresh,
        )
        try:
            yield info
        finally:
            stop_fn()
        return

    shared_dir: Path = tmp_path_factory.getbasetemp().parent
    suffix = "pgbouncer" if use_pgbouncer else "direct"
    lock = FileLock(str(shared_dir / f"pg_{pg_version}_{suffix}.lock"))
    state_file = shared_dir / f"pg_{pg_version}_{suffix}.json"
    owner_stop: Callable[[], None] | None = None

    with lock:
        if state_file.is_file():
            state = json.loads(state_file.read_text())
            state["refs"] += 1
            state_file.write_text(json.dumps(state))
            info = PgContainerInfo(**state["info"])
        else:
            owner_stop, info = _start_pg_container(
                pg_version,
                use_pgbouncer=use_pgbouncer,
                image_override=image_str,
                fresh_container=fresh,
            )
            state_file.write_text(
                json.dumps(
                    {
                        "refs": 1,
                        "info": {
                            "major_version": info.major_version,
                            "host": info.host,
                            "port": info.port,
                            "user": info.user,
                            "password": info.password,
                            "database": info.database,
                            "pgbouncer": info.pgbouncer,
                            "container_id": info.container_id,
                            "admin_dsn": info.admin_dsn,
                        },
                    }
                )
            )

    try:
        yield info
    finally:
        with lock:
            state = json.loads(state_file.read_text())
            state["refs"] -= 1
            state_file.write_text(json.dumps(state))
            remaining = state["refs"]

        if owner_stop is not None:
            deadline = time.monotonic() + 600.0
            while remaining > 0 and time.monotonic() < deadline:
                time.sleep(0.05)
                with lock:
                    remaining = json.loads(state_file.read_text())["refs"]
            owner_stop()


@pytest.fixture
async def pg_db(pg_info: PgContainerInfo, admin_pool: pgd.Pool) -> AsyncIterator[TestDB]:
    """Per-test `TestDB` pinned to its own isolated PostgreSQL database (parallel-safe!)."""
    db_name = f"t_{uuid.uuid4().hex[:12]}"
    from tests.test_support.fixtures import (
        create_test_database,
        register_test_db_name,
        unregister_test_db_name,
        worker_db_dsn,
    )

    try:
        await create_test_database(admin_pool, db_name, template="pgdorm_template")
    except pgd.errors.PostgresError:
        admin = await pgd.Pool.connect(pg_info.dsn, max_size=1, pool_mode=pg_info.pool_mode)
        await admin.create_schema(db_name, if_not_exists=False)
        pool = await pgd.Pool.connect(
            pg_info.dsn,
            max_size=4,
            search_path=db_name,
            pool_mode=pg_info.pool_mode,
        )
        try:
            yield TestDB(pool, db_name)
        finally:
            import pgdorm.migrate as pgdm
            import pgdorm.migrate._catalog as pgm_catalog

            await pool.close()
            ledger_rows = await admin.all(
                pgd.select(pgdm.PgClass)
                .columns(pgdm.PgClass.relname)
                .join(pgdm.PgNamespace)
                .where(
                    (pgdm.PgNamespace.nspname == pgm_catalog.PGDORM_SCHEMA)
                    & (pgdm.PgClass.relname == "migration_record")
                )
            )
            if ledger_rows:
                await admin.execute(
                    pgd.delete(pgdm.MigrationRecord).where(
                        pgdm.MigrationRecord.target_schema == db_name
                    )
                )
            await admin.drop_schema(db_name, if_exists=True, cascade=True)
            await admin.close()
        return

    db_dsn = worker_db_dsn(pg_info, db_name)
    pool = await pgd.Pool.connect(
        db_dsn,
        max_size=4,
        search_path="public",
        pool_mode=pg_info.pool_mode,
    )
    test_db = TestDB(pool, "public", dsn=db_dsn)
    register_test_db_name(test_db, db_name)
    try:
        yield test_db
    finally:
        unregister_test_db_name(test_db)
        await pool.close()
        await admin_pool.drop_database(db_name, if_exists=True, force=True)


@pytest.fixture
def pg_snapshot(snapshot: Any) -> Any:
    return snapshot.use_extension(_PgdormSnapshotExt)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "requires_docker: Test explicitly spins up Docker containers (deselected without Docker).",
    )
    hermetic.install_hermetic_subprocess_guard()


def pytest_runtest_setup(item: pytest.Item) -> None:
    hermetic.set_active_test_relpath(hermetic.resolve_test_relpath(item.path, item.nodeid))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown() -> Iterator[None]:
    try:
        yield
    finally:
        hermetic.set_active_test_relpath(None)

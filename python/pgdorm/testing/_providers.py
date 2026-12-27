"""Local PostgreSQL provider resolution (`native` -> `warm-docker` -> `testcontainers`)."""

import os
import re
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from pgdorm.testing._containers import (
    PG18_IMAGE,
    PgContainerInfo,
    _acquire_file_lock,
    _LazyPostgresContainer,
    _register_worker,
    _release_worker,
    postgres_container,
)
from pgdorm.testing._native_pg import (
    BOOTSTRAP_SQL,
    NATIVE_PG_TEST_PASSWORD,
    NativePgCluster,
    find_native_pg_binaries,
)
from pgdorm.testing._warm_docker import is_docker_available, start_warm_docker_pg

type PgTestBackend = Literal["auto", "native", "docker"]

_IMAGE_MAJOR_RE = re.compile(r"^postgres:(\d+)(?:[-.].*)?$")
_EPHEMERAL_PG_CMD = (
    "postgres -c shared_preload_libraries=pg_stat_statements "
    "-c pg_stat_statements.track=all "
    "-c pg_stat_statements.max=20000 "
    "-c fsync=off -c synchronous_commit=off -c full_page_writes=off"
)


def resolve_test_backend(explicit: str | None = None) -> PgTestBackend:
    """Resolve `PGDORM_TEST_BACKEND` (`auto` | `native` | `docker`)."""
    raw = explicit if explicit is not None else os.environ.get("PGDORM_TEST_BACKEND", "auto")
    norm = raw.strip().lower() or "auto"
    if norm == "auto":
        return "auto"
    if norm == "native":
        return "native"
    if norm == "docker":
        return "docker"
    raise ValueError(
        f"Invalid PGDORM_TEST_BACKEND={raw!r}; expected 'auto', 'native', or 'docker'."
    )


def parse_pg_major_from_image(image: str) -> int | None:
    """Extract major version integer from standard `postgres:<major>[-alpine]` image tags."""
    match = _IMAGE_MAJOR_RE.match(image.strip())
    return int(match.group(1)) if match is not None else None


def _is_fresh_container_requested(fresh_container: bool) -> bool:
    return fresh_container or os.environ.get("PGDORM_FRESH_CONTAINER", "").strip() in (
        "1",
        "true",
        "yes",
    )


def _bootstrap_ephemeral_pg(ctr: _LazyPostgresContainer, bootstrap_sql: str) -> None:
    code, output = ctr.exec(
        ["psql", "-U", "postgres", "-d", "pgdorm", "-v", "ON_ERROR_STOP=1", "-c", bootstrap_sql]
    )
    if code != 0:
        ctr.stop()
        raise RuntimeError(f"Failed to bootstrap ephemeral PG container: {output.decode()}")
    t_code, t_out = ctr.exec(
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
        ctr.stop()
        raise RuntimeError(f"Failed to create pgdorm_template: {t_out.decode()}")


def _try_start_native_pg(
    major: int, *, chosen: PgTestBackend
) -> tuple[Callable[[], None], PgContainerInfo] | None:
    bins = find_native_pg_binaries(major)
    if bins is not None:
        cluster = NativePgCluster(major=major, binaries=bins).start()
        info = PgContainerInfo(
            major_version=major,
            host=cluster.host,
            port=cluster.port,
            user=cluster.user,
            password=cluster.password,
            database=cluster.database,
            admin_dsn=cluster.admin_dsn,
        )
        return cluster.stop, info
    if chosen == "native":
        raise RuntimeError(
            f"PGDORM_TEST_BACKEND=native requested, but native PostgreSQL {major} binaries "
            "were not found."
        )
    return None


def start_local_postgres(
    major: int,
    *,
    image: str | None = None,
    command: str | None = None,
    fresh_container: bool = False,
    backend: str | None = None,
    bootstrap_sql: str | None = BOOTSTRAP_SQL,
) -> tuple[Callable[[], None], PgContainerInfo]:
    """Start local PostgreSQL following priority: `native` -> `warm-docker` -> `testcontainers`."""
    chosen = resolve_test_backend(backend)
    custom_image = image is not None and parse_pg_major_from_image(image) != major
    if chosen in ("auto", "native") and command is None and not custom_image:
        native_res = _try_start_native_pg(major, chosen=chosen)
        if native_res is not None:
            return native_res

    use_fresh = _is_fresh_container_requested(fresh_container)
    if not use_fresh and command is None and not custom_image and is_docker_available():
        stop_fn, host, port, cid = start_warm_docker_pg(
            major,
            image=image,
            bootstrap_sql=bootstrap_sql,
        )
        info = PgContainerInfo(
            major_version=major,
            host=host,
            port=port,
            user="postgres",
            password=NATIVE_PG_TEST_PASSWORD,
            database="pgdorm",
            container_id=cid,
        )
        return stop_fn, info

    resolved_image = image or (PG18_IMAGE if major == 18 else f"postgres:{major}-alpine")
    effective_cmd = (
        command if command is not None else (_EPHEMERAL_PG_CMD if bootstrap_sql else None)
    )
    ctr = postgres_container(image=resolved_image, command=effective_cmd)
    ctr.start()
    if bootstrap_sql:
        _bootstrap_ephemeral_pg(ctr, bootstrap_sql)
    wrapped = ctr.get_wrapped_container()
    cid_raw = getattr(wrapped, "id", None)
    info = PgContainerInfo(
        major_version=major,
        host=ctr.get_container_host_ip(),
        port=int(ctr.get_exposed_port(5432)),
        user=ctr.username,
        password=ctr.password,
        database=ctr.dbname,
        container_id=str(cid_raw) if cid_raw is not None else None,
    )
    return ctr.stop, info


def _default_starter(
    image: str,
    command: str | None,
    *,
    fresh_container: bool = False,
) -> tuple[str, Callable[[], None]]:
    major = parse_pg_major_from_image(image)
    if major is not None and command is None:
        stop_fn, info = start_local_postgres(
            major,
            image=image,
            fresh_container=fresh_container,
            bootstrap_sql=None,
        )
        return info.dsn, stop_fn
    ctr = postgres_container(image=image, command=command)
    ctr.start()
    return ctr.get_connection_url(), ctr.stop


@contextmanager
def _shared_postgres_dsn(
    lock_dir: Path,
    *,
    dsn: str | None = None,
    image: str = PG18_IMAGE,
    command: str | None = None,
    worker_id: str = "master",
    fresh_container: bool = False,
    _starter: Callable[[], tuple[str, Callable[[], None]]] | None = None,
) -> Generator[str]:
    if dsn:
        yield dsn
        return
    env_dsn = os.environ.get("PGDORM_TEST_DSN")
    if env_dsn:
        yield env_dsn
        return

    starter = (
        _starter
        if _starter is not None
        else lambda: _default_starter(image, command, fresh_container=fresh_container)
    )
    if worker_id == "master":
        url, stop_fn = starter()
        try:
            yield url
        finally:
            stop_fn()
        return

    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = _acquire_file_lock(lock_dir / "pgdorm_pg.lock")
    state_path = lock_dir / "pgdorm_pg_state.json"
    url, stop_fn_opt = _register_worker(state_path, lock, worker_id, starter)
    try:
        yield url
    finally:
        _release_worker(state_path, lock, worker_id, stop_fn_opt)


_start_postgres_container = _default_starter

__all__ = [
    "PgTestBackend",
    "_bootstrap_ephemeral_pg",
    "_default_starter",
    "_is_fresh_container_requested",
    "_shared_postgres_dsn",
    "_start_postgres_container",
    "parse_pg_major_from_image",
    "resolve_test_backend",
    "start_local_postgres",
]

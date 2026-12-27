"""Reusable labelled Docker PostgreSQL provider (`org.pgdorm.testing.pg=<major>`)."""

import importlib
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Protocol

from pgdorm.testing._native_pg import BOOTSTRAP_SQL, NATIVE_PG_TEST_PASSWORD

WARM_DOCKER_LABEL = "org.pgdorm.testing.pg"

_WARM_PG_CMD = (
    "postgres -c shared_preload_libraries=pg_stat_statements "
    "-c pg_stat_statements.track=all "
    "-c pg_stat_statements.max=20000 "
    "-c fsync=off -c synchronous_commit=off -c full_page_writes=off"
)


class _DockerContainerProto(Protocol):
    @property
    def id(self) -> str | None: ...
    @property
    def status(self) -> str: ...
    @property
    def attrs(self) -> Mapping[str, object]: ...

    def start(self) -> None: ...
    def reload(self) -> None: ...
    def exec_run(self, cmd: Sequence[str]) -> tuple[int, bytes]: ...


class _DockerContainersProto(Protocol):
    def list(
        self,
        *,
        all: bool = False,  # noqa: A002
        filters: Mapping[str, str] | None = None,
    ) -> Sequence[_DockerContainerProto]: ...
    def run(
        self,
        image: str,
        *,
        command: str,
        detach: bool,
        ports: Mapping[str, tuple[str, int | None]],
        environment: Mapping[str, str],
        labels: Mapping[str, str],
    ) -> _DockerContainerProto: ...


class _DockerClientProto(Protocol):
    containers: _DockerContainersProto

    def ping(self) -> bool: ...
    def close(self) -> None: ...


class _DockerModProto(Protocol):
    def from_env(self) -> _DockerClientProto: ...


def _import_docker() -> _DockerModProto:
    try:
        mod: _DockerModProto = importlib.import_module("docker")
    except ImportError as exc:
        raise ImportError(
            "docker SDK is required for warm Docker PostgreSQL containers; "
            'install it with: uv add --dev "pgdorm[testing]"'
        ) from exc
    return mod


def is_docker_available() -> bool:
    """Return True if the `docker` SDK can ping a running Docker daemon."""
    try:
        client = _import_docker().from_env()
    except Exception:  # noqa: BLE001 — missing SDK or unreachable daemon
        return False
    try:
        return bool(client.ping())
    except Exception:  # noqa: BLE001 — daemon unreachable
        return False
    finally:
        client.close()


def _extract_host_port(container: _DockerContainerProto) -> tuple[str, int]:
    net = container.attrs.get("NetworkSettings")
    ports = net.get("Ports") if isinstance(net, Mapping) else None
    bindings = ports.get("5432/tcp") if isinstance(ports, Mapping) else None
    if not isinstance(bindings, Sequence) or not bindings or not isinstance(bindings[0], Mapping):
        raise RuntimeError("Warm PostgreSQL Docker container has no published 5432/tcp port.")
    host = str(bindings[0].get("HostIp") or "127.0.0.1")
    if host in ("0.0.0.0", "::", ""):  # noqa: S104 — map wildcard binding to loopback
        host = "127.0.0.1"
    return host, int(str(bindings[0].get("HostPort")))


def _wait_container_ready(
    container: _DockerContainerProto, database: str, timeout: float = 30.0
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rc, _ = container.exec_run(["pg_isready", "-U", "postgres", "-d", database])
        if int(rc) == 0:
            return
        time.sleep(0.1)
    raise TimeoutError("Timed out waiting for warm PostgreSQL Docker container readiness.")


def _bootstrap_container(
    container: _DockerContainerProto, database: str, bootstrap_sql: str | None
) -> None:
    if bootstrap_sql:
        rc, out = container.exec_run(
            ["psql", "-U", "postgres", "-d", database, "-v", "ON_ERROR_STOP=1", "-c", bootstrap_sql]
        )
        if int(rc) != 0:
            raise RuntimeError(f"Failed to bootstrap warm PG container: {out!r}")
    rc_chk, out_chk = container.exec_run(
        [
            "psql",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-tAc",
            "SELECT 1 FROM pg_database WHERE datname = 'pgdorm_template'",
        ]
    )
    if int(rc_chk) == 0 and out_chk.strip() == b"1":
        return
    rc_tpl, out_tpl = container.exec_run(
        [
            "psql",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f"CREATE DATABASE pgdorm_template TEMPLATE {database} STRATEGY = FILE_COPY;",
        ]
    )
    if int(rc_tpl) != 0:
        raise RuntimeError(f"Failed to create pgdorm_template on warm PG container: {out_tpl!r}")


def _noop_stop() -> None:
    return None


def start_warm_docker_pg(
    major: int,
    *,
    image: str | None = None,
    password: str = NATIVE_PG_TEST_PASSWORD,
    database: str = "pgdorm",
    bootstrap_sql: str | None = BOOTSTRAP_SQL,
) -> tuple[Callable[[], None], str, int, str]:
    """Reuse or create a labelled Docker PG container (`org.pgdorm.testing.pg=<major>`)."""
    client = _import_docker().from_env()
    resolved_image = image or f"postgres:{major}-alpine"
    try:
        existing = client.containers.list(
            all=True,
            filters={"label": f"{WARM_DOCKER_LABEL}={major}"},
        )
        if existing:
            container = existing[0]
            if container.status != "running":
                container.start()
            container.reload()
        else:
            container = client.containers.run(
                resolved_image,
                command=_WARM_PG_CMD,
                detach=True,
                ports={"5432/tcp": ("127.0.0.1", None)},
                environment={
                    "POSTGRES_USER": "postgres",
                    "POSTGRES_PASSWORD": password,
                    "POSTGRES_DB": database,
                },
                labels={WARM_DOCKER_LABEL: str(major)},
            )
            container.reload()
        _wait_container_ready(container, database)
        _bootstrap_container(container, database, bootstrap_sql)
        host, port = _extract_host_port(container)
        return _noop_stop, host, port, str(container.id)
    finally:
        client.close()


__all__ = [
    "WARM_DOCKER_LABEL",
    "is_docker_available",
    "start_warm_docker_pg",
]

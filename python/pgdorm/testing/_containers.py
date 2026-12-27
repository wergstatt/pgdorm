"""Lazy PostgreSQL testcontainers wrapper and xdist-coordinated state primitives."""

import importlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, Self

from pgdorm.testing._native_pg import BOOTSTRAP_SQL, NATIVE_PG_TEST_PASSWORD
from pgdorm.typing import PoolMode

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


class _PgContainerProto(Protocol):
    username: str
    password: str
    dbname: str
    port: int

    def start(self) -> Self: ...
    def stop(self, *args: object, **kwargs: object) -> None: ...
    def with_command(self, command: str) -> Self: ...
    def get_connection_url(self, *args: object, **kwargs: object) -> str: ...
    def get_container_host_ip(self) -> str: ...
    def get_exposed_port(self, port: int | str) -> str: ...
    def get_wrapped_container(self) -> object: ...
    def exec(self, command: list[str] | str) -> tuple[int, bytes]: ...
    def __enter__(self) -> Self: ...
    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> object: ...


PG18_IMAGE = "postgres:18-alpine"

PG19_IMAGE = "postgres:19-alpine"

_MISSING_TESTCONTAINERS_MSG = (
    "testcontainers[postgres] is required for postgres_container(); "
    'install it with: uv add --dev "pgdorm[testing]"'
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PgContainerInfo:
    major_version: int
    host: str
    port: int
    user: str
    password: str
    database: str
    pgbouncer: bool = False
    container_id: str | None = None
    dsn_override: str | None = None
    pool_mode_override: PoolMode | None = None
    admin_dsn: str | None = None

    @property
    def dsn(self) -> str:
        if self.dsn_override is not None:
            return self.dsn_override
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"

    @property
    def pool_mode(self) -> PoolMode:
        if self.pool_mode_override is not None:
            return self.pool_mode_override
        return PoolMode.TRANSACTION if self.pgbouncer else PoolMode.DIRECT

    @property
    def is_external(self) -> bool:
        return self.dsn_override is not None


def _import_postgres_container_cls() -> Callable[..., _PgContainerProto]:
    try:
        mod = importlib.import_module("testcontainers.community.postgres")
    except ImportError:
        try:
            mod = importlib.import_module("testcontainers.postgres")
        except ImportError as exc:
            raise ImportError(_MISSING_TESTCONTAINERS_MSG) from exc
    cls = getattr(mod, "PostgresContainer", None)
    if cls is None:
        raise ImportError(_MISSING_TESTCONTAINERS_MSG)
    return cls


class _LazyPostgresContainer:
    """Lazy wrapper around `testcontainers` PostgresContainer that avoids early Docker connects."""

    def __init__(
        self,
        *,
        cls: Callable[..., _PgContainerProto],
        image: str,
        username: str,
        password: str,
        dbname: str,
        command: str | None,
    ) -> None:
        self._cls = cls
        self.image = image
        self.username = username
        self.password = password
        self.dbname = dbname
        self.port = 5432
        self.driver = ""
        self._command = command
        self._queued_calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []
        self._inner: _PgContainerProto | None = None

    def _materialize(self) -> _PgContainerProto:
        if self._inner is None:
            inner = self._cls(
                image=self.image,
                username=self.username,
                password=self.password,
                dbname=self.dbname,
                driver=None,
            )
            if self._command is not None:
                inner.with_command(self._command)
            for name, args, kwargs in self._queued_calls:
                getattr(inner, name)(*args, **kwargs)
            self._inner = inner
        return self._inner

    def start(self) -> Self:
        self._materialize().start()
        return self

    def stop(self, *args: object, **kwargs: object) -> None:
        if self._inner is not None:
            self._inner.stop(*args, **kwargs)

    def __enter__(self) -> _PgContainerProto:
        return self._materialize().__enter__()

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        if self._inner is not None:
            self._inner.__exit__(exc_type, exc_val, exc_tb)

    def get_connection_url(self, *args: object, **kwargs: object) -> str:
        url = str(self._materialize().get_connection_url(*args, **kwargs))
        return url.replace("postgresql+psycopg2://", "postgresql://")

    def get_container_host_ip(self) -> str:
        return str(self._materialize().get_container_host_ip())

    def get_exposed_port(self, port: int | str) -> str:
        return str(self._materialize().get_exposed_port(port))

    def get_wrapped_container(self) -> object:
        return self._materialize().get_wrapped_container()

    def exec(self, command: list[str] | str) -> tuple[int, bytes]:
        return self._materialize().exec(command)

    def __getattr__(self, name: str) -> Any:  # typing-boundary: lazy testcontainers proxy
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        if self._inner is not None:
            return getattr(self._inner, name)
        cls_attr = getattr(self._cls, name, None)
        if cls_attr is None:
            raise AttributeError(name)
        if name.startswith("with_") or name == "waiting_for":

            def _queued(*args: object, **kwargs: object) -> _LazyPostgresContainer:
                self._queued_calls.append((name, args, kwargs))
                return self

            return _queued
        return getattr(self._materialize(), name)


def postgres_container(
    *,
    image: str = PG18_IMAGE,
    username: str = "postgres",
    password: str = NATIVE_PG_TEST_PASSWORD,
    dbname: str = "pgdorm",
    command: str | None = None,
) -> _LazyPostgresContainer:
    cls = _import_postgres_container_cls()
    return _LazyPostgresContainer(
        cls=cls,
        image=image,
        username=username,
        password=password,
        dbname=dbname,
        command=command,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class _SharedPgState:
    dsn: str
    owner: str
    workers: tuple[str, ...]

    def to_json(self) -> str:
        return json.dumps(
            {"dsn": self.dsn, "owner": self.owner, "workers": list(self.workers)},
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, text: str) -> _SharedPgState:
        raw = json.loads(text)
        if not isinstance(raw, Mapping):
            raise TypeError("Expected JSON object for shared PostgreSQL state.")
        dsn = raw.get("dsn")
        owner = raw.get("owner")
        workers = raw.get("workers")
        if not isinstance(dsn, str) or not isinstance(owner, str) or not isinstance(workers, list):
            raise TypeError("Malformed shared PostgreSQL state JSON.")
        return cls(dsn=dsn, owner=owner, workers=tuple(str(w) for w in workers))


def _acquire_file_lock(lock_path: Path) -> AbstractContextManager[object]:
    filelock = importlib.import_module("filelock")
    lock: AbstractContextManager[object] = filelock.FileLock(str(lock_path))
    return lock


def _register_worker(
    state_path: Path,
    lock: AbstractContextManager[object],
    worker_id: str,
    starter: Callable[[], tuple[str, Callable[[], None]]],
) -> tuple[str, Callable[[], None] | None]:
    with lock:
        if state_path.exists():
            st = _SharedPgState.from_json(state_path.read_text(encoding="utf-8"))
            workers = (*st.workers, worker_id) if worker_id not in st.workers else st.workers
            state_path.write_text(
                _SharedPgState(dsn=st.dsn, owner=st.owner, workers=workers).to_json(),
                encoding="utf-8",
            )
            return st.dsn, None
        url, stop_fn = starter()
        st = _SharedPgState(dsn=url, owner=worker_id, workers=(worker_id,))
        state_path.write_text(st.to_json(), encoding="utf-8")
        return url, stop_fn


def _release_worker(
    state_path: Path,
    lock: AbstractContextManager[object],
    worker_id: str,
    stop_fn: Callable[[], None] | None,
) -> None:
    if stop_fn is None:
        with lock:
            if state_path.exists():
                st = _SharedPgState.from_json(state_path.read_text(encoding="utf-8"))
                remaining = tuple(w for w in st.workers if w != worker_id)
                state_path.write_text(
                    _SharedPgState(dsn=st.dsn, owner=st.owner, workers=remaining).to_json(),
                    encoding="utf-8",
                )
        return

    deadline = time.monotonic() + 30.0
    while True:
        with lock:
            if not state_path.exists():
                break
            st = _SharedPgState.from_json(state_path.read_text(encoding="utf-8"))
            remaining = tuple(w for w in st.workers if w != worker_id)
            if not remaining or time.monotonic() >= deadline:
                state_path.unlink(missing_ok=True)
                break
            state_path.write_text(
                _SharedPgState(dsn=st.dsn, owner=st.owner, workers=remaining).to_json(),
                encoding="utf-8",
            )
        time.sleep(0.02)
    stop_fn()


__all__ = [
    "PG18_IMAGE",
    "PG19_IMAGE",
    "WARM_DOCKER_LABEL",
    "PgContainerInfo",
    "_LazyPostgresContainer",
    "_SharedPgState",
    "_acquire_file_lock",
    "_import_postgres_container_cls",
    "_register_worker",
    "_release_worker",
    "is_docker_available",
    "postgres_container",
    "start_warm_docker_pg",
]

import fcntl
import hashlib
import json
import os
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self

from pgdorm.typing import PoolMode

PG18_IMAGE = "postgres:18-alpine"
PG19_IMAGE = "postgres:19-alpine"
_TESTING_EXTRA_HINT = 'Install optional testing dependencies: uv add --dev "pgdorm[testing]"'


class _WrappedContainerProto(Protocol):
    @property
    def id(self) -> str | None: ...


class PostgresContainer(Protocol):
    """Minimal protocol for a `testcontainers` PostgreSQL container (zero eager import)."""

    image: str
    username: str
    password: str
    dbname: str
    port: int
    driver: str
    _command: str | None
    env: dict[str, str]

    def start(self) -> Self: ...
    def stop(self, *, force: bool = True, delete_volume: bool = True) -> None: ...
    def get_container_host_ip(self) -> str: ...
    def get_exposed_port(self, port: int) -> str: ...
    def get_connection_url(self, host: str | None = None, driver: str | None = None) -> str: ...
    def exec(self, command: str | list[str]) -> tuple[int, bytes]: ...
    def get_wrapped_container(self) -> _WrappedContainerProto: ...
    def get_docker_client(self) -> object: ...
    def with_command(self, command: str) -> Self: ...
    def with_env(self, key: str, value: str) -> Self: ...
    def with_network(self, network: object) -> Self: ...
    def with_network_aliases(self, *aliases: str) -> Self: ...
    def waiting_for(self, strategy: object) -> Self: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None: ...


class _ContainerFactory(Protocol):
    def __call__(
        self,
        *,
        image: str,
        username: str,
        password: str,
        dbname: str,
        port: int,
        driver: str | None,
    ) -> PostgresContainer: ...


def _load_testcontainers() -> tuple[_ContainerFactory, str]:
    try:
        from testcontainers.community.postgres import (  # noqa: PLC0415 — optional [testing] extra
            PostgresContainer as ContainerCls,
        )
        from testcontainers.core.config import (  # noqa: PLC0415 — optional [testing] extra
            testcontainers_config,
        )
    except ModuleNotFoundError as exc:
        raise ImportError(
            f"`postgres_container()` requires `testcontainers`. {_TESTING_EXTRA_HINT}"
        ) from exc
    return ContainerCls, str(testcontainers_config.hub_image_name_prefix)  # ty: ignore[invalid-explicit-return]


@dataclass(frozen=True, kw_only=True, slots=True)
class PgContainerInfo:
    """Connection metadata for a running PostgreSQL test container or external `--dsn`."""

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
        return (
            self.dsn_override
            if self.dsn_override is not None
            else f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"
        )

    @property
    def pool_mode(self) -> PoolMode:
        if self.pool_mode_override is not None:
            return self.pool_mode_override
        return PoolMode.TRANSACTION if self.pgbouncer else PoolMode.DIRECT

    @property
    def is_external(self) -> bool:
        return self.dsn_override is not None


class _LazyPostgresContainer:
    """Composition proxy deferring `PostgresContainer` (and `DockerClient`) creation until use."""

    def __init__(
        self,
        *,
        image: str,
        username: str,
        password: str,
        dbname: str,
        command: str | None,
        port: int = 5432,
    ) -> None:
        container_cls, prefix = _load_testcontainers()
        self._container_cls = container_cls
        self._raw_image = image
        self.image = prefix + image
        self.username = username
        self.password = password
        self.dbname = dbname
        self.port = port
        self.driver = ""
        self._command = command
        self._inner: PostgresContainer | None = None
        self._pending: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def _materialize(self) -> PostgresContainer:
        if self._inner is None:
            ctr = self._container_cls(
                image=self._raw_image,
                username=self.username,
                password=self.password,
                dbname=self.dbname,
                port=self.port,
                driver=None,
            )
            if self._command is not None:
                ctr = ctr.with_command(self._command)
            for method_name, args, kwargs in self._pending:
                getattr(ctr, method_name)(*args, **kwargs)
            self._pending.clear()
            self._inner = ctr
        return self._inner

    def stop(self, *, force: bool = True, delete_volume: bool = True) -> None:
        if self._inner is not None:
            self._inner.stop(force=force, delete_volume=delete_volume)

    def __enter__(self) -> PostgresContainer:
        return self._materialize().__enter__()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.stop()

    def __getattr__(
        self, name: str
    ) -> Any:  # typing-boundary: delegates testcontainers container attributes and fluent builders
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        if self._inner is None and (name.startswith("with_") or name == "waiting_for"):
            if not hasattr(self._container_cls, name):
                raise AttributeError(name)

            def _defer(
                *args: Any,  # typing-boundary: forwards fluent testcontainers method args
                **kwargs: Any,  # typing-boundary: forwards fluent testcontainers method kwargs
            ) -> Self:
                self._pending.append((name, args, kwargs))
                return self

            return _defer
        return getattr(self._materialize(), name)


def postgres_container(
    *,
    image: str = PG18_IMAGE,
    username: str = "postgres",
    password: str = "pgdorm_test_password",  # noqa: S107 — local testcontainer default
    dbname: str = "pgdorm",
    command: str | None = None,
) -> PostgresContainer:
    """Build a configured `testcontainers` PostgreSQL container (`driver=None`, `PG18_IMAGE`).

    Defers connecting to the Docker daemon until `get_docker_client()` / `start()` is invoked,
    so callers can construct and inspect the container config even when no daemon is reachable.
    """
    return _LazyPostgresContainer(  # ty: ignore[invalid-explicit-return]
        image=image,
        username=username,
        password=password,
        dbname=dbname,
        command=command,
    )


def _start_postgres_container(image: str, command: str | None) -> tuple[str, Callable[[], None]]:
    ctr = postgres_container(image=image, command=command)
    ctr.start()
    host = ctr.get_container_host_ip()
    port = int(ctr.get_exposed_port(5432))
    url = f"postgresql://{ctr.username}:{ctr.password}@{host}:{port}/{ctr.dbname}"
    return url, ctr.stop


@contextmanager
def _interprocess_lock(lock_path: Path) -> Generator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@dataclass(frozen=True, kw_only=True, slots=True)
class _SharedPgState:
    refs: int
    dsn: str

    def to_json(self) -> str:
        return json.dumps({"refs": self.refs, "dsn": self.dsn})

    @classmethod
    def from_json(cls, text: str) -> _SharedPgState:
        raw: object = json.loads(text)
        if not isinstance(raw, dict):
            raise TypeError(f"Expected JSON object in shared PG state file, got {type(raw)}")
        return cls(refs=int(raw.get("refs", 0)), dsn=str(raw.get("dsn", "")))


def _acquire_shared_dsn(
    lock_path: Path,
    state_file: Path,
    starter: Callable[[], tuple[str, Callable[[], None]]],
) -> tuple[str, Callable[[], None] | None]:
    with _interprocess_lock(lock_path):
        if state_file.is_file():
            state = _SharedPgState.from_json(state_file.read_text(encoding="utf-8"))
            updated = _SharedPgState(refs=state.refs + 1, dsn=state.dsn)
            state_file.write_text(updated.to_json(), encoding="utf-8")
            return state.dsn, None
        dsn, stop_fn = starter()
        state_file.write_text(_SharedPgState(refs=1, dsn=dsn).to_json(), encoding="utf-8")
        return dsn, stop_fn


def _release_shared_dsn(
    lock_path: Path,
    state_file: Path,
    owner_stop: Callable[[], None] | None,
    *,
    drain_timeout: float = 300.0,
) -> None:
    with _interprocess_lock(lock_path):
        state = _SharedPgState.from_json(state_file.read_text(encoding="utf-8"))
        remaining = max(0, state.refs - 1)
        state_file.write_text(
            _SharedPgState(refs=remaining, dsn=state.dsn).to_json(), encoding="utf-8"
        )
    if owner_stop is None:
        return
    deadline = time.monotonic() + drain_timeout
    while remaining > 0 and time.monotonic() < deadline:
        time.sleep(0.05)
        with _interprocess_lock(lock_path):
            remaining = _SharedPgState.from_json(state_file.read_text(encoding="utf-8")).refs
    try:
        owner_stop()
    finally:
        state_file.unlink(missing_ok=True)


@contextmanager
def _shared_postgres_dsn(
    tmp_dir: Path,
    *,
    image: str = PG18_IMAGE,
    command: str | None = None,
    dsn: str | None = None,
    worker_id: str = "master",
    _starter: Callable[[], tuple[str, Callable[[], None]]] | None = None,
) -> Generator[str]:
    """Yield one PostgreSQL DSN shared across pytest-xdist workers (or an external DSN)."""
    resolved = dsn or os.environ.get("PGDORM_TEST_DSN") or None
    if resolved is not None:
        yield resolved
        return
    starter = _starter or (lambda: _start_postgres_container(image, command))
    if worker_id == "master":
        started_dsn, stop_fn = starter()
        try:
            yield started_dsn
        finally:
            stop_fn()
        return
    key = hashlib.sha256(f"{image}\0{command or ''}".encode()).hexdigest()[:12]
    lock_path = tmp_dir / f"pgdorm_pg_{key}.lock"
    state_file = tmp_dir / f"pgdorm_pg_{key}.json"
    shared_dsn, owner_stop = _acquire_shared_dsn(lock_path, state_file, starter)
    try:
        yield shared_dsn
    finally:
        _release_shared_dsn(lock_path, state_file, owner_stop)

"""Lazy PostgreSQL testcontainers wrapper and xdist-coordinated container sharing."""

import importlib
import json
import os
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Self

from pgdorm.typing import PoolMode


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

    def __getattr__(self, name: str) -> object:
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
    password: str = "pgdorm_test_password",  # noqa: S107 — ephemeral testcontainer default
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


def _default_starter(image: str, command: str | None) -> tuple[str, Callable[[], None]]:
    ctr = postgres_container(image=image, command=command)
    ctr.start()
    return ctr.get_connection_url(), ctr.stop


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


@contextmanager
def _shared_postgres_dsn(
    lock_dir: Path,
    *,
    dsn: str | None = None,
    image: str = PG18_IMAGE,
    command: str | None = None,
    worker_id: str = "master",
    _starter: Callable[[], tuple[str, Callable[[], None]]] | None = None,
) -> Generator[str]:
    if dsn:
        yield dsn
        return
    env_dsn = os.environ.get("PGDORM_TEST_DSN")
    if env_dsn:
        yield env_dsn
        return

    starter = _starter if _starter is not None else lambda: _default_starter(image, command)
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
    "PG18_IMAGE",
    "PG19_IMAGE",
    "PgContainerInfo",
    "_SharedPgState",
    "_shared_postgres_dsn",
    "_start_postgres_container",
    "postgres_container",
]

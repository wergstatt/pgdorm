from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from pgdorm._pgdorm import RustSession
from pgdorm.enums import PoolMode


@dataclass(frozen=True, kw_only=True, slots=True)
class ConnectSpec:
    dsn: str
    max_size: int = 8
    search_path: str | Sequence[str] | None = None
    pool_mode: PoolMode = PoolMode.DIRECT
    prepared_statements: bool = True
    prepare_threshold: int = 1
    acquire_timeout: float | None = 30.0
    max_waiting: int | None = None
    max_queries: int | None = None
    max_lifetime: float | None = None
    idle_timeout: float | None = None
    test_before_acquire: bool = False
    application_name: str | None = None
    after_connect: Callable[[RustSession], Awaitable[None]] | None = None
    password: str | Callable[[], str | Awaitable[str]] | None = None

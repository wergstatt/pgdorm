"""First-class testing helpers for pgdorm (PostgreSQL 18+ test harness)."""

from __future__ import annotations

from dataclasses import dataclass

from pgdorm.pool import Pool


@dataclass(frozen=True, slots=True)
class PgContainerInfo:
    """Connection metadata for a running PostgreSQL test container."""

    major_version: int
    host: str
    port: int
    user: str
    password: str
    database: str

    @property
    def dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"


class TestDB(Pool):
    """Test-scoped Pool pinned to an isolated PostgreSQL schema."""

    __test__ = False
    __slots__ = ("schema",)

    def __init__(self, pool: Pool, schema: str) -> None:
        super().__init__(pool._rust, search_path=schema)
        self.schema = schema

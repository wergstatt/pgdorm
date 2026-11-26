"""First-class testing helpers for pgdorm (PostgreSQL 18+ test harness)."""

from __future__ import annotations

from dataclasses import dataclass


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

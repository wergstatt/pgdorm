from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pgdorm._pgdorm import RustPoolStats
from pgdorm.runtime._trace import WireFlushInfo


@dataclass(frozen=True, kw_only=True, slots=True)
class PoolStats:
    max_size: int
    connections_idle: int
    connections_in_use: int
    connections_opened: int
    connections_closed: int
    queries_executed: int
    rtts_total: int
    prepared_hits: int
    prepared_misses: int
    errors_total: int
    acquire_wait_us_total: int

    @property
    def connections_open(self) -> int:
        return self.connections_idle + self.connections_in_use

    @property
    def prepared_hit_ratio(self) -> float:
        total = self.prepared_hits + self.prepared_misses
        return 0.0 if total == 0 else self.prepared_hits / total

    @classmethod
    def from_raw(cls, raw: RustPoolStats) -> PoolStats:
        return cls(
            max_size=raw.max_size,
            connections_idle=raw.connections_idle,
            connections_in_use=raw.connections_in_use,
            connections_opened=raw.connections_opened,
            connections_closed=raw.connections_closed,
            queries_executed=raw.queries_executed,
            rtts_total=raw.rtts_total,
            prepared_hits=raw.prepared_hits,
            prepared_misses=raw.prepared_misses,
            errors_total=raw.errors_total,
            acquire_wait_us_total=raw.acquire_wait_us_total,
        )


@runtime_checkable
class TelemetryHook(Protocol):
    def on_flush(self, event: WireFlushInfo) -> None: ...

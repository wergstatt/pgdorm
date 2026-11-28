import logging
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pgdorm.runtime._trace import WireFlushInfo

type OtelAttrValue = str | int | float | bool


@runtime_checkable
class _OtelSetAttribute(Protocol):
    def set_attribute(self, key: str, value: OtelAttrValue) -> None: ...


@runtime_checkable
class _OtelEndable(Protocol):
    def end(self) -> None: ...


class OtelTracer(Protocol):
    def start_span(
        self,
        name: str,
        *,
        attributes: dict[str, OtelAttrValue],
    ) -> object: ...  # typing-boundary: duck-typed OTel span (may omit set_attribute/end)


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
    def from_raw(cls, raw: dict[str, int]) -> PoolStats:
        return cls(
            max_size=raw["max_size"],
            connections_idle=raw["connections_idle"],
            connections_in_use=raw["connections_in_use"],
            connections_opened=raw["connections_opened"],
            connections_closed=raw["connections_closed"],
            queries_executed=raw["queries_executed"],
            rtts_total=raw["rtts_total"],
            prepared_hits=raw["prepared_hits"],
            prepared_misses=raw["prepared_misses"],
            errors_total=raw["errors_total"],
            acquire_wait_us_total=raw["acquire_wait_us_total"],
        )


@runtime_checkable
class TelemetryHook(Protocol):
    def on_flush(self, event: WireFlushInfo) -> None: ...


class LoggingTelemetry:
    """Structured stdlib logging adapter for wire flushes, slow queries, and PG errors."""

    __slots__ = ("log_all", "logger", "slow_query_ms")

    def __init__(
        self,
        logger: logging.Logger | None = None,
        *,
        slow_query_ms: float = 100.0,
        log_all: bool = False,
    ) -> None:
        self.logger = logger or logging.getLogger("pgdorm.wire")
        self.slow_query_ms = slow_query_ms
        self.log_all = log_all

    def on_flush(self, event: WireFlushInfo) -> None:
        wall_ms = event.wall_us / 1000.0
        ops = tuple(s.op_tag for s in event.statements if s.op_tag is not None)
        hits = sum(1 for s in event.statements if s.prepared_hit)
        extra = {
            "pgdorm_ops": ops,
            "pgdorm_rtts": event.sync_count,
            "pgdorm_statements": len(event.statements),
            "pgdorm_wall_ms": wall_ms,
            "pgdorm_pool_wait_us": event.pool_wait_us,
            "pgdorm_bytes_sent": event.bytes_sent,
            "pgdorm_bytes_recv": event.bytes_recv,
            "pgdorm_prepared_hits": hits,
            "pgdorm_sqlstate": event.error_sqlstate,
        }
        op_label = ",".join(ops) if ops else "untagged"
        if event.error_sqlstate is not None or event.error_message is not None:
            self.logger.error(
                "pgdorm flush failed ops=%s sqlstate=%s wall_ms=%.2f msg=%s",
                op_label,
                event.error_sqlstate or "unknown",
                wall_ms,
                event.error_message or "",
                extra=extra,
            )
        elif wall_ms >= self.slow_query_ms:
            self.logger.warning(
                "pgdorm slow flush ops=%s stmts=%d wall_ms=%.2f hits=%d/%d",
                op_label,
                len(event.statements),
                wall_ms,
                hits,
                len(event.statements),
                extra=extra,
            )
        elif self.log_all:
            self.logger.debug(
                "pgdorm flush ops=%s stmts=%d wall_ms=%.2f hits=%d/%d",
                op_label,
                len(event.statements),
                wall_ms,
                hits,
                len(event.statements),
                extra=extra,
            )


class OtelTelemetry:
    """Zero-dependency OpenTelemetry span adapter accepting any duck-typed OTel `Tracer`."""

    __slots__ = ("db_name", "record_sql", "server_address", "tracer")

    def __init__(
        self,
        tracer: OtelTracer,
        *,
        db_name: str | None = None,
        server_address: str | None = None,
        record_sql: bool = False,
    ) -> None:
        self.tracer = tracer
        self.db_name = db_name
        self.server_address = server_address
        self.record_sql = record_sql

    def on_flush(self, event: WireFlushInfo) -> None:
        ops = [s.op_tag for s in event.statements if s.op_tag is not None]
        summary = ", ".join(ops) if ops else "postgresql.flush"
        span_name = f"postgresql {summary}" if ops else "postgresql.flush"
        hits = sum(1 for s in event.statements if s.prepared_hit)
        attrs: dict[str, OtelAttrValue] = {
            "db.system.name": "postgresql",
            "db.query.summary": summary,
            "pgdorm.rtts": event.sync_count,
            "pgdorm.statement_count": len(event.statements),
            "pgdorm.prepared_hits": hits,
            "pgdorm.bytes_sent": event.bytes_sent,
            "pgdorm.bytes_recv": event.bytes_recv,
            "pgdorm.wall_us": event.wall_us,
            "pgdorm.pool_wait_us": event.pool_wait_us,
        }
        if self.db_name is not None:
            attrs["db.namespace"] = self.db_name
        if self.server_address is not None:
            attrs["server.address"] = self.server_address
        if self.record_sql and event.statements:
            attrs["db.query.text"] = "\n;\n".join(s.sql for s in event.statements)
        if event.error_sqlstate is not None:
            attrs["db.response.status_code"] = event.error_sqlstate
            attrs["error.type"] = event.error_sqlstate
        elif event.error_message is not None:
            attrs["error.type"] = "pgdorm.error"

        span = self.tracer.start_span(span_name, attributes=attrs)
        try:
            if event.error_message is not None and isinstance(span, _OtelSetAttribute):
                span.set_attribute("pgdorm.error_message", event.error_message)
        finally:
            if isinstance(span, _OtelEndable):
                span.end()

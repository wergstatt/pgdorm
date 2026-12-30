"""ContextVar-isolated wire trace recorder, N+1 detector, and telemetry dispatcher."""

import itertools
from collections.abc import Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from pgdorm.model import JsonValue
from pgdorm.runtime._primitives._options import WireFlushInfo
from pgdorm.runtime._primitives._wire_types import ExecutedStmtInfo


@dataclass(frozen=True, kw_only=True, slots=True)
class NPlusOnePattern:
    """Repeated single-statement wire flush pattern flagged as an N+1 query loop."""

    count: int
    shape_hash: int
    op_tag: str | None
    sql: str


class TraceRecorder:
    """Task-local sink capturing WireFlushInfo events for 0, 1, many, or all pools."""

    __slots__ = ("_events", "_pool_ids", "per_statement_timing")

    def __init__(
        self,
        target: object = None,
        *,
        sink: list[WireFlushInfo] | None = None,
        per_statement_timing: bool = False,
    ) -> None:
        self._events: list[WireFlushInfo] = sink if sink is not None else []
        self.per_statement_timing = per_statement_timing
        if target is None:
            self._pool_ids: frozenset[int] | None = None
        elif isinstance(target, (list, tuple, set, frozenset)):
            self._pool_ids = frozenset(_pool_id_of(item) for item in target)
        else:
            self._pool_ids = frozenset((_pool_id_of(target),))

    def matches(self, pool_id: int) -> bool:
        return self._pool_ids is None or pool_id in self._pool_ids

    def record(self, event: WireFlushInfo) -> None:
        self._events.append(event)

    def snapshot(self) -> tuple[WireFlushInfo, ...]:
        return tuple(self._events)


@runtime_checkable
class HasPoolId(Protocol):
    pool_id: int


def _pool_id_of(obj: object) -> int:
    if isinstance(obj, int):
        return obj
    if isinstance(obj, HasPoolId):
        return obj.pool_id
    return id(obj)


_ACTIVE_TRACES: ContextVar[tuple[TraceRecorder, ...]] = ContextVar(
    "_pgdorm_active_traces",
    default=(),
)
_ACTIVE_TX_META: ContextVar[tuple[int, int | None] | None] = ContextVar(
    "_pgdorm_active_tx_meta",
    default=None,
)
_RETRY_TX_CTX: ContextVar[tuple[int, int] | None] = ContextVar(
    "_pgdorm_retry_tx_ctx",
    default=None,
)
_TX_ID_SEQ = itertools.count(1)


def next_global_tx_id() -> int:
    """Allocate a monotonic logical transaction identifier for telemetry correlation."""
    return next(_TX_ID_SEQ)


def active_tx_meta() -> tuple[int, int | None] | None:
    """Return `(tx_id, attempt)` for the currently executing transaction wire call, if any."""
    return _ACTIVE_TX_META.get()


def set_active_tx_meta(tx_id: int, attempt: int | None) -> Token[tuple[int, int | None] | None]:
    """Bind `(tx_id, attempt)` for the duration of a transaction wire call."""
    return _ACTIVE_TX_META.set((tx_id, attempt))


def reset_active_tx_meta(token: Token[tuple[int, int | None] | None]) -> None:
    """Restore previous transaction telemetry context."""
    _ACTIVE_TX_META.reset(token)


def current_retry_tx_ctx() -> tuple[int, int] | None:
    """Return `(tx_id, attempt)` when opening a transaction inside `retry_transaction()`."""
    return _RETRY_TX_CTX.get()


def set_retry_tx_ctx(tx_id: int, attempt: int) -> Token[tuple[int, int] | None]:
    """Bind logical `(tx_id, attempt)` across retries of `retry_transaction()`."""
    return _RETRY_TX_CTX.set((tx_id, attempt))


def reset_retry_tx_ctx(token: Token[tuple[int, int] | None]) -> None:
    """Restore previous retry transaction context."""
    _RETRY_TX_CTX.reset(token)


def trace_wants_per_stmt_timing(pool_id: int) -> bool:
    """Return True if any active task-local Trace on `pool_id` requested per-statement timing."""
    recorders = _ACTIVE_TRACES.get()
    if not recorders:
        return False
    return any(rec.per_statement_timing and rec.matches(pool_id) for rec in recorders)


def emit_trace_flush(pool_id: int, event: WireFlushInfo) -> None:
    """Fast-path dispatch of a WireFlushInfo event to all active task-local TraceRecorders."""
    recorders = _ACTIVE_TRACES.get()
    if not recorders:
        return
    for rec in recorders:
        if rec.matches(pool_id):
            rec.record(event)


class Trace:
    """Async context manager recording wire RTTs, bytes, statements, and N+1 diagnostics."""

    __slots__ = ("_events", "_recorder", "_token")

    def __init__(self, target: object = None, *, per_statement_timing: bool = False) -> None:
        self._events: list[WireFlushInfo] = []
        self._recorder = TraceRecorder(
            target, sink=self._events, per_statement_timing=per_statement_timing
        )
        self._token: Token[tuple[TraceRecorder, ...]] | None = None

    async def __aenter__(self) -> Self:
        cur = _ACTIVE_TRACES.get()
        self._token = _ACTIVE_TRACES.set((*cur, self._recorder))
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._token is not None:
            _ACTIVE_TRACES.reset(self._token)
            self._token = None

    @property
    def events(self) -> list[WireFlushInfo]:
        return list(self._events)

    @property
    def flushes(self) -> list[WireFlushInfo]:
        return list(self._events)

    @property
    def rtts(self) -> int:
        return sum(ev.sync_count for ev in self._events)

    @property
    def wall_us(self) -> int:
        return sum(ev.wall_us for ev in self._events)

    @property
    def statements(self) -> list[ExecutedStmtInfo]:
        out: list[ExecutedStmtInfo] = []
        for ev in self._events:
            out.extend(ev.statements)
        return out

    @property
    def statement_count(self) -> int:
        return len(self.statements)

    @property
    def sqls(self) -> tuple[str, ...]:
        return tuple(s.sql for s in self.statements)

    @property
    def all_prepared_cache_hits(self) -> bool:
        stmts = [s for s in self.statements if s.shape_hash != 0]
        if not stmts:
            stmts = self.statements
        return bool(stmts) and all(s.prepared_hit for s in stmts)

    def n_plus_1_patterns(self, *, threshold: int = 3) -> list[NPlusOnePattern]:
        if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < 2:
            raise ValueError(f"threshold must be >= 2, got {threshold!r}")
        counts: dict[int, int] = {}
        sample: dict[int, ExecutedStmtInfo] = {}
        for ev in self._events:
            if len(ev.statements) != 1:
                continue
            st = ev.statements[0]
            if st.shape_hash == 0:
                continue
            counts[st.shape_hash] = counts.get(st.shape_hash, 0) + 1
            sample.setdefault(st.shape_hash, st)
        patterns = [
            NPlusOnePattern(
                count=cnt,
                shape_hash=sh,
                op_tag=sample[sh].op_tag,
                sql=sample[sh].sql,
            )
            for sh, cnt in counts.items()
            if cnt >= threshold
        ]
        patterns.sort(key=lambda p: (-p.count, p.shape_hash))
        return patterns

    def assert_no_n_plus_1(self, *, threshold: int = 3) -> None:
        patterns = self.n_plus_1_patterns(threshold=threshold)
        if not patterns:
            return
        lines = [
            f"  - {p.count}x {p.op_tag or f'shape:{p.shape_hash}'} ({p.sql[:80]})" for p in patterns
        ]
        raise AssertionError("Detected N+1 query pattern(s):\n" + "\n".join(lines))

    def format_report(self) -> str:
        lines = [
            f"pgdorm Trace: {self.rtts} RTT(s), {self.statement_count} stmt(s), {self.wall_us}us",
        ]
        for idx, ev in enumerate(self._events, start=1):
            lines.append(
                f"  Flush {idx}: sync={ev.sync_count} "
                f"stmts={len(ev.statements)} wall={ev.wall_us}us"
            )
            for st in ev.statements:
                hit = "HIT" if st.prepared_hit else "MISS"
                tag = f" [{st.op_tag}]" if st.op_tag else ""
                lines.append(f"    - ({hit}){tag} {st.sql}")
        return "\n".join(lines)

    def to_snapshot_dict(self) -> dict[str, JsonValue]:
        return {
            "rtts": self.rtts,
            "statement_count": self.statement_count,
            "statements": [
                {"sql": s.sql, "op_tag": s.op_tag, "prepared_hit": s.prepared_hit}
                for s in self.statements
            ],
        }


def make_multi_pool_trace(
    targets: Sequence[object], *, per_statement_timing: bool = False
) -> Trace:
    return Trace(list(targets), per_statement_timing=per_statement_timing)

"""PostgreSQL SAVEPOINT async context manager with nested on_commit and temp-table scoping."""

from types import TracebackType
from typing import Protocol, Self

from pgdorm.runtime._primitives import SubtransactionLimitError, TxOptions, WireStmt


class _SavepointTx(Protocol):
    _aborted: bool
    _on_commit_cbs: list[object]
    _options: TxOptions
    _pending_temp_tables: set[str]
    _savepoint_count: int
    _savepoint_depth: int
    _tx_temp_tables: set[str]

    def _require_open(self) -> None: ...
    async def _drain_active_stream(self) -> None: ...
    async def _ensure_begun_and_exec(self, stmts: list[WireStmt]) -> list[object]: ...
    async def _exec_raw(self, stmts: list[WireStmt]) -> list[object]: ...


class Savepoint:
    """Async context manager wrapping a PostgreSQL SAVEPOINT with nested on_commit scoping."""

    __slots__ = (
        "_name",
        "_parent_cb_len",
        "_saved_pending_temps",
        "_saved_tx_temps",
        "_tx",
    )

    def __init__(self, tx: _SavepointTx, name: str) -> None:
        self._tx = tx
        self._name = name
        self._parent_cb_len = 0
        self._saved_pending_temps: set[str] = set()
        self._saved_tx_temps: set[str] = set()

    async def __aenter__(self) -> Self:
        self._tx._require_open()
        await self._tx._drain_active_stream()
        if self._tx._savepoint_count >= self._tx._options.max_savepoints:
            raise SubtransactionLimitError(
                f"PostgreSQL subtransaction limit exceeded "
                f"(max_savepoints={self._tx._options.max_savepoints})"
            )
        self._tx._savepoint_count += 1
        self._tx._savepoint_depth += 1
        self._parent_cb_len = len(self._tx._on_commit_cbs)
        self._saved_pending_temps = set(self._tx._pending_temp_tables)
        self._saved_tx_temps = set(self._tx._tx_temp_tables)
        try:
            await self._tx._ensure_begun_and_exec(
                [WireStmt(sql=f"SAVEPOINT {self._name}", cacheable=False)]
            )
        except BaseException:
            self._tx._savepoint_depth -= 1
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._tx._savepoint_depth = max(0, self._tx._savepoint_depth - 1)
        await self._tx._drain_active_stream()
        if self._tx._aborted:
            del self._tx._on_commit_cbs[self._parent_cb_len :]
            self._tx._pending_temp_tables = self._saved_pending_temps
            self._tx._tx_temp_tables = self._saved_tx_temps
            return
        if exc_type is not None:
            del self._tx._on_commit_cbs[self._parent_cb_len :]
            self._tx._pending_temp_tables = self._saved_pending_temps
            self._tx._tx_temp_tables = self._saved_tx_temps
            await self._tx._exec_raw(
                [
                    WireStmt(sql=f"ROLLBACK TO SAVEPOINT {self._name}", cacheable=False),
                    WireStmt(sql=f"RELEASE SAVEPOINT {self._name}", cacheable=False),
                ]
            )
        else:
            await self._tx._exec_raw(
                [WireStmt(sql=f"RELEASE SAVEPOINT {self._name}", cacheable=False)]
            )

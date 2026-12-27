"""Transaction async context manager (`_TxContext`) owning connection acquire/commit/release."""

from types import TracebackType
from typing import cast

from pgdorm.enums import PoolMode
from pgdorm.runtime._exec._read_tx import ReadTransaction
from pgdorm.runtime._exec._tx_settings import materialize_tx_local_settings
from pgdorm.runtime._primitives import (
    PgErrorFields,
    PoolEngine,
    TxOptions,
    WireStmt,
    pg_error_from_fields,
)


class _TxContext[TxT: ReadTransaction]:
    """Async context manager acquiring a connection and managing Transaction lifecycle."""

    __slots__ = (
        "_engine",
        "_local_settings",
        "_options",
        "_pool_mode",
        "_search_path",
        "_tx",
        "_tx_cls",
    )

    def __init__(
        self,
        engine: PoolEngine,
        *,
        search_path: str | None,
        pool_mode: PoolMode,
        options: TxOptions,
        tx_cls: type[ReadTransaction],
    ) -> None:
        self._engine = engine
        self._search_path = search_path
        self._pool_mode = pool_mode
        self._options = options
        self._local_settings = materialize_tx_local_settings(options)
        self._tx_cls = tx_cls
        self._tx: ReadTransaction | None = None

    async def __aenter__(self) -> TxT:
        conn = await self._engine.acquire()
        tx = self._tx_cls(
            self._engine,
            conn,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=self._options,
            local_settings=self._local_settings,
        )
        self._tx = tx
        return cast(TxT, tx)  # typing-boundary: _tx_cls is type[TxT] bound to ReadTransaction

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        tx = self._tx
        if tx is None:
            return
        try:
            await tx._drain_active_stream()
            if tx._committed:
                return
            is_aborted = tx._aborted or tx._conn.tx_status == b"E"
            if exc_type is not None or is_aborted:
                tx._on_commit_cbs.clear()
                tx._pending_temp_tables.clear()
                tx._rolled_back = True
                if tx._begun and not tx._conn.is_closed and not tx._conn.poisoned:
                    await tx._exec_raw([WireStmt(sql="ROLLBACK", cacheable=False)])
                if exc_type is None and is_aborted:
                    raise pg_error_from_fields(
                        PgErrorFields(
                            sqlstate="25P02",
                            message=(
                                "current transaction is aborted, commands ignored until end of "
                                "transaction block"
                            ),
                        )
                    )
                return
            if tx._begun:
                await tx._exec_raw([WireStmt(sql="COMMIT")])
            await tx._finish_fused_commit()
        finally:
            self._engine.release(tx._conn)
            self._tx = None

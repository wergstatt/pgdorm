from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from types import TracebackType

from pgdorm._pgdorm import RustPool, RustTx
from pgdorm.enums import IsolationLevel, PoolMode, _require_opt_enum
from pgdorm.runtime._executors import ReadTransaction, Transaction


class _TxContext(AbstractAsyncContextManager[ReadTransaction]):
    """Slotted tx CM shared by `ReadPool` and `Pool`; skips commit after `pipeline(commit=True)`."""

    __slots__ = (
        "_deferrable",
        "_isolation",
        "_local_settings",
        "_max_savepoints",
        "_pool_mode",
        "_read_only",
        "_rust_pool",
        "_rust_tx",
        "_search_path",
        "_tx",
    )

    def __init__(
        self,
        rust_pool: RustPool,
        *,
        search_path: str | None,
        pool_mode: PoolMode,
        isolation: IsolationLevel | None,
        read_only: bool,
        deferrable: bool,
        local_settings: Mapping[str, str] | None,
        max_savepoints: int = 64,
    ) -> None:
        _require_opt_enum(isolation, IsolationLevel, param="isolation")
        self._rust_pool = rust_pool
        self._search_path = search_path
        self._pool_mode = pool_mode
        self._isolation = isolation
        self._read_only = read_only
        self._deferrable = deferrable
        self._local_settings = local_settings
        self._max_savepoints = max_savepoints
        self._rust_tx: RustTx | None = None
        self._tx: ReadTransaction | None = None

    async def __aenter__(self) -> ReadTransaction:
        settings = list(self._local_settings.items()) if self._local_settings else None
        rust_tx = await self._rust_pool.begin(
            isolation=self._isolation,
            read_only=self._read_only,
            deferrable=self._deferrable,
            local_settings=settings,
            max_savepoints=self._max_savepoints,
        )
        self._rust_tx = rust_tx
        tx_cls: type[ReadTransaction] = ReadTransaction if self._read_only else Transaction
        tx = tx_cls(rust_tx, search_path=self._search_path, pool_mode=self._pool_mode)
        self._tx = tx
        return tx

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        rust_tx = self._rust_tx
        tx = self._tx
        assert rust_tx is not None
        if exc_type is not None:
            if isinstance(tx, Transaction):
                tx._clear_on_commit()
            await rust_tx.rollback()
        else:
            if not (isinstance(tx, Transaction) and tx._committed):
                await rust_tx.commit()
            if isinstance(tx, Transaction) and tx._on_commit_callbacks:
                await tx._run_on_commit()

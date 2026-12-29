"""Zero-cost slotted role-scoped pool views (`ScopedReadPool`, `ScopedPool`)."""

from collections.abc import Awaitable, Callable
from typing import Literal, overload

from pgdorm._compat import frozendict
from pgdorm.enums import PoolMode
from pgdorm.model import Role
from pgdorm.runtime._exec import (
    _MISSING,
    ReadTransaction,
    Transaction,
    TxEnvelope,
    _TxContext,
    merge_scoped_settings,
    prepare_scoped_tx_options,
    run_retry_transaction,
)
from pgdorm.runtime._pool._pool_mixins import _PoolReadMixin, _PoolWriteMixin
from pgdorm.runtime._primitives import ExplainOptions, PoolEngine, RetryPolicy, TxOptions


class ScopedReadPool(_PoolReadMixin):
    """Zero-cost slotted read-only pool view executing every operation under a fixed pg.Role."""

    __slots__ = (
        "_base_envelope",
        "_base_settings",
        "_engine",
        "_pool_mode",
        "_role",
        "_search_path",
    )
    _read_only_pool: bool = True

    def __init__(
        self,
        engine: PoolEngine,
        *,
        role: Role,
        base_settings: tuple[tuple[str, str], ...],
        search_path: str | None,
        pool_mode: PoolMode,
    ) -> None:
        self._engine = engine
        self._role = role
        self._base_settings = base_settings
        self._base_envelope = TxEnvelope.for_standalone(
            engine, read_only=self._read_only_pool, local_settings=base_settings
        )
        self._search_path = search_path
        self._pool_mode = pool_mode

    @property
    def role(self) -> Role:
        return self._role

    @property
    def local_settings(self) -> frozendict[str, str]:
        return frozendict(self._base_settings)

    @property
    def pool_mode(self) -> PoolMode:
        return self._pool_mode

    @property
    def search_path(self) -> str | None:
        return self._search_path

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(role={self._role.name!r}, mode={self._pool_mode.value!r}, "
            f"dsn={self._engine.redacted_dsn!r})"
        )

    def _resolve_explain_settings(
        self, options: ExplainOptions | None
    ) -> tuple[tuple[str, str], ...]:
        if options is not None:
            if options.role is not None:
                raise ValueError(
                    "Cannot override 'role' inside a ScopedPool/ScopedReadPool explain()"
                )
            if options.local_settings is not None:
                return tuple(
                    merge_scoped_settings(self._base_settings, options.local_settings).items()
                )
        return self._base_settings

    def read_transaction(
        self,
        options: TxOptions | None = None,
    ) -> _TxContext[ReadTransaction]:
        merged = prepare_scoped_tx_options(self._base_settings, options, force_read_only=True)
        return _TxContext(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=merged,
            read_only=True,
        )


class ScopedPool(_PoolWriteMixin, ScopedReadPool):
    """Zero-cost slotted read-write pool view executing every operation under a fixed pg.Role."""

    __slots__ = ()
    _read_only_pool: bool = False

    def read_only(self) -> ScopedReadPool:
        return ScopedReadPool(
            self._engine,
            role=self._role,
            base_settings=self._base_settings,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )

    def _open_tx(
        self, options: TxOptions | None = None, *, read_only: bool | None = None
    ) -> _TxContext[ReadTransaction] | _TxContext[Transaction]:
        merged = prepare_scoped_tx_options(
            self._base_settings, options, force_read_only=(read_only is True)
        )
        return _TxContext(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=merged,
            read_only=(merged.read_only is True),
        )

    @overload
    def transaction(
        self, options: TxOptions | None = None, *, read_only: Literal[True]
    ) -> _TxContext[ReadTransaction]: ...

    @overload
    def transaction(
        self, options: TxOptions | None = None, *, read_only: Literal[False] | None = None
    ) -> _TxContext[Transaction]: ...

    def transaction(
        self, options: TxOptions | None = None, *, read_only: bool | None = None
    ) -> _TxContext[ReadTransaction] | _TxContext[Transaction]:
        return self._open_tx(options, read_only=read_only)

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[True],
    ) -> R: ...

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[False] | None = None,
    ) -> R: ...

    async def retry_transaction[R](
        self,
        fn: Callable[..., Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: bool | None = None,
    ) -> R:
        return await run_retry_transaction(
            lambda: self._open_tx(options, read_only=read_only),
            fn,
            retry=retry,
        )


__all__ = [
    "_MISSING",
    "ScopedPool",
    "ScopedReadPool",
]

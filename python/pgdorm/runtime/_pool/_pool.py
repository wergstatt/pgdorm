"""Full read-write PostgreSQL connection pool facade (`Pool`)."""

from pgdorm.model import Role
from pgdorm.runtime._exec import prepare_tx_settings
from pgdorm.runtime._pool._pool_mixins import _PoolDdlMixin, _PoolTxMixin
from pgdorm.runtime._pool._read_pool import ReadPool
from pgdorm.runtime._pool._scoped import ScopedPool
from pgdorm.runtime._primitives import LocalSettings


class Pool(_PoolDdlMixin, _PoolTxMixin, ReadPool):
    """Primary async PostgreSQL connection pool supporting read/write queries, DDL, and COPY."""

    __slots__ = ()
    _read_only_pool: bool = False

    def read_only(self) -> ReadPool:
        return ReadPool._from_engine(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            owns_pool=False,
            registry=self._registry,
        )

    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedPool:
        prepared = prepare_tx_settings(local_settings, role=role)
        assert prepared is not None
        return ScopedPool(
            self._engine,
            role=role,
            base_settings=tuple(prepared.items()),
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )

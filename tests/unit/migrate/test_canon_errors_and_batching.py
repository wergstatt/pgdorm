"""Unit tests for canonicalization fatal SQLSTATE handling, existing-table guards, and batching."""

import importlib
from typing import Any, Self

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.runtime import PostgresError

PgErrorFields = importlib.import_module("pgdorm.runtime._primitives").PgErrorFields


class _StubPipeHandle:
    def all(self) -> list[object]:
        return []


class _StubPipe:
    def __init__(self, *, fail_exc: Exception | None = None) -> None:
        self._fail_exc = fail_exc

    def _enqueue(
        self, stmt: object, compiled: object, *, with_handle: bool = True
    ) -> _StubPipeHandle:
        if self._fail_exc is not None:
            raise self._fail_exc
        return _StubPipeHandle()

    def add(self, stmt: object) -> _StubPipeHandle:
        return _StubPipeHandle()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_a: object) -> None:
        return None


class _StubSavepoint:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_a: object) -> None:
        return None


class _StubTx:
    def __init__(self, *, fail_exc: Exception | None = None) -> None:
        self._fail_exc = fail_exc

    def savepoint(self) -> _StubSavepoint:
        return _StubSavepoint()

    async def _execute_ddl(self, ddl: object) -> None:
        if self._fail_exc is not None:
            raise self._fail_exc

    def pipeline(self, *, commit: bool = False) -> _StubPipe:
        return _StubPipe(fail_exc=self._fail_exc)


class _CountingCanonPool:
    def __init__(self, *, fail_exc: Exception | None = None) -> None:
        self._fail_exc = fail_exc
        self.tx_count = 0

    def transaction(self, *, options: pgd.TxOptions | None = None) -> Any:
        self.tx_count += 1
        tx = _StubTx(fail_exc=self._fail_exc)

        class _Ctx:
            async def __aenter__(self) -> _StubTx:
                return tx

            async def __aexit__(self, *_a: object) -> None:
                return None

        return _Ctx()


async def test_canon_raises_on_fatal_sqlstates_and_existing_table_failures() -> None:
    canon_mod: Any = importlib.import_module("pgdorm.migrate._catalog._canon")
    canon_mod._TABLE_CANON_CACHE.clear()
    try:
        for code, expected_msg in (
            ("42501", "TEMPORARY privilege"),
            ("53200", "53200"),
            ("08006", "08006"),
            ("57014", "57014"),
            ("58000", "58000"),
        ):
            err = PostgresError(
                "pg refused", fields=PgErrorFields(sqlstate=code, message="refused")
            )
            with pytest.raises(pgdm.MigrationError, match=expected_msg):
                canon_mod._raise_if_fatal_canon_error(err)

        # Non-fatal SQLSTATE and suppressed 42501 (for policy-stub creation) do not raise
        canon_mod._raise_if_fatal_canon_error(
            PostgresError("missing ext", fields=PgErrorFields(sqlstate="42704", message="missing"))
        )
        canon_mod._raise_if_fatal_canon_error(
            PostgresError("perm", fields=PgErrorFields(sqlstate="42501", message="perm")),
            fatal_on_42501=False,
        )

        tbl = pgdm.TableSnapshot(
            name="account",
            schema="public",
            columns=(pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),),
            checks=(pgdm.CheckSnapshot(name="ck_id", expr_sql="id > 0"),),
        )
        snap = pgdm.SchemaSnapshot(schema="public", tables={"account": tbl})

        # Fatal 42501 during fast 1-RTT canonicalization propagates immediately as MigrationError
        perm_err = PostgresError(
            "permission denied",
            fields=PgErrorFields(
                sqlstate="42501",
                message='permission denied to create temporary tables in database "app"',
            ),
        )
        with pytest.raises(pgdm.MigrationError, match=r"42501.*TEMPORARY privilege"):
            await canon_mod.canonicalize_snapshot_with_pg(
                _CountingCanonPool(fail_exc=perm_err), snap
            )

        # Non-fatal schema error raises when the table already exists in the DB
        dep_err = PostgresError(
            "missing type",
            fields=PgErrorFields(sqlstate="42704", message='type "custom_enum" does not exist'),
        )
        with pytest.raises(pgdm.MigrationError, match=r"Cannot compare existing table.*account"):
            await canon_mod.canonicalize_snapshot_with_pg(
                _CountingCanonPool(fail_exc=dep_err),
                snap,
                existing_tables=frozenset({"account"}),
            )

        # Same non-fatal error is tolerated when the table is new (not in existing_tables)
        res_new = await canon_mod.canonicalize_snapshot_with_pg(
            _CountingCanonPool(fail_exc=dep_err),
            snap,
            existing_tables=frozenset({"other_table"}),
        )
        assert res_new.tables["account"] == tbl

        # Refreshing an existing key in _TABLE_CANON_CACHE keeps size bounded without clearing
        canon_mod._store_canon_cache("dup_k", tbl)
        canon_mod._store_canon_cache("dup_k", tbl)
        assert list(canon_mod._TABLE_CANON_CACHE) == ["dup_k"]
    finally:
        canon_mod._TABLE_CANON_CACHE.clear()


async def test_canon_splits_large_schemas_into_bounded_batches() -> None:
    canon_mod: Any = importlib.import_module("pgdorm.migrate._catalog._canon")
    canon_mod._TABLE_CANON_CACHE.clear()
    try:
        tables = {
            f"t_{i:03d}": pgdm.TableSnapshot(
                name=f"t_{i:03d}",
                schema="public",
                columns=(pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),),
                checks=(pgdm.CheckSnapshot(name=f"ck_{i}", expr_sql="id > 0"),),
            )
            for i in range(70)
        }
        pool = _CountingCanonPool()
        await canon_mod.canonicalize_snapshot_with_pg(
            pool, pgdm.SchemaSnapshot(schema="public", tables=tables)
        )
        # 70 tables at batch size 32 -> 3 transactions (32 + 32 + 6)
        assert pool.tx_count == 3
        assert len(canon_mod._TABLE_CANON_CACHE) == 70
    finally:
        canon_mod._TABLE_CANON_CACHE.clear()


async def test_canon_cache_lru_retains_active_schema_and_bounds_size() -> None:
    canon_mod: Any = importlib.import_module("pgdorm.migrate._catalog._canon")
    canon_mod._TABLE_CANON_CACHE.clear()
    try:
        active_tables = {
            f"active_{i:03d}": pgdm.TableSnapshot(
                name=f"active_{i:03d}",
                schema="public",
                columns=(pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),),
                checks=(pgdm.CheckSnapshot(name=f"ck_active_{i}", expr_sql="id > 0"),),
            )
            for i in range(600)
        }
        active_snap = pgdm.SchemaSnapshot(schema="public", tables=active_tables)
        pool = _CountingCanonPool()

        await canon_mod.canonicalize_snapshot_with_pg(pool, active_snap)
        initial_txs = pool.tx_count
        assert initial_txs == (600 + canon_mod._CANON_BATCH_SIZE - 1) // canon_mod._CANON_BATCH_SIZE
        assert len(canon_mod._TABLE_CANON_CACHE) == 600

        # Churn 10,000 distinct table definitions in chunks while re-planning the active
        # 600-table schema between chunks; true LRU keeps active entries warm (0 extra TXs)
        # and bounds total cache entries to _CANON_CACHE_MAX_SIZE.
        max_sz = canon_mod._CANON_CACHE_MAX_SIZE
        chunk = 2_000
        for round_idx in range(5):
            base = round_idx * chunk
            for j in range(chunk):
                idx = base + j
                churn_tbl = pgdm.TableSnapshot(
                    name=f"churn_{idx:05d}",
                    schema="public",
                    columns=(pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),),
                    checks=(pgdm.CheckSnapshot(name=f"ck_churn_{idx}", expr_sql="id > 0"),),
                )
                canon_mod._store_canon_cache(f"churn_key_{idx}", churn_tbl)
            assert len(canon_mod._TABLE_CANON_CACHE) <= max_sz

            await canon_mod.canonicalize_snapshot_with_pg(pool, active_snap)
            assert pool.tx_count == initial_txs

        assert len(canon_mod._TABLE_CANON_CACHE) == max_sz
    finally:
        canon_mod._TABLE_CANON_CACHE.clear()


async def test_canon_fallback_partial_index_success_and_policy_retry_recovery() -> None:
    canon_mod: Any = importlib.import_module("pgdorm.migrate._catalog._canon")
    canon_mod._TABLE_CANON_CACHE.clear()

    class _RetryTx(_StubTx):
        def __init__(self) -> None:
            super().__init__()
            self.policy_calls = 0

        async def _execute_ddl(self, ddl: object) -> None:
            sql = str(getattr(ddl, "sql", ""))
            if "CREATE INDEX" in sql and "_pgd_cix_0_1" in sql:
                raise RuntimeError("second index fails")
            if "CREATE POLICY" in sql:
                self.policy_calls += 1
                if self.policy_calls == 1:
                    raise RuntimeError("first policy attempt needs stub table")

    class _RetryPool:
        def transaction(self, *, options: pgd.TxOptions | None = None) -> Any:
            tx = _RetryTx()

            class _Ctx:
                async def __aenter__(self) -> _RetryTx:
                    return tx

                async def __aexit__(self, *_a: object) -> None:
                    return None

            return _Ctx()

    tbl = pgdm.TableSnapshot(
        name="secure_tbl",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),
            pgdm.ColumnSnapshot(name="name", pg_type="text"),
        ),
        indexes=(
            pgdm.IndexSnapshot(name="ix_ok", columns=("name",), where_sql="id > 0"),
            pgdm.IndexSnapshot(name="ix_fail", columns=("name",), where_sql="id > 1"),
        ),
        rls_enabled=True,
        policies=(
            pgdm.PolicySnapshot(name="pol_ok", cmd=pgdm.enums.PolicyCmd.SELECT, using_sql="id > 0"),
        ),
    )
    snap = pgdm.SchemaSnapshot(schema="public", tables={"secure_tbl": tbl})
    try:
        _, idx_map, _, failed, _ = await canon_mod._run_fallback_canon(
            _RetryPool(), snap, has_trgm=False
        )
        assert "secure_tbl:ix_ok" in idx_map
        assert "secure_tbl:ix_fail" not in idx_map
        assert "secure_tbl" in failed
    finally:
        canon_mod._TABLE_CANON_CACHE.clear()

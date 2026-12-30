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
        fb = await canon_mod._run_fallback_canon(_RetryPool(), snap, has_trgm=False)
        assert "secure_tbl:ix_ok" in fb.idx_alias_map
        assert "secure_tbl:ix_fail" not in fb.idx_alias_map
        assert "secure_tbl" in fb.failed_tables
    finally:
        canon_mod._TABLE_CANON_CACHE.clear()


async def test_policy_rewrite_helpers_and_canon_report_unformatted() -> None:
    canon_mod: Any = importlib.import_module("pgdorm.migrate._catalog._canon")
    helpers: Any = importlib.import_module("pgdorm.migrate._catalog._canon_helpers")
    upgrade_mod: Any = importlib.import_module("pgdorm.migrate._exec._upgrade")

    # Schema-prefix rewrite skips literals, comments, type casts, and function calls
    sql = (
        "EXISTS (SELECT 1 FROM shop.visit WHERE visit.held = false "
        "AND visit.kind = 'shop.visit'::shop.visit_kind "
        "AND shop.helper_fn(visit.id) = 1 /* shop.visit */ "
        "AND visit.id = note.visit_id)"
    )
    rewritten = helpers.rewrite_schema_table_refs(
        sql, {"shop": "_pgdm_cs_0"}, {"shop": frozenset({"visit", "note"})}
    )
    assert "FROM _pgdm_cs_0.visit WHERE" in rewritten
    assert "'shop.visit'::shop.visit_kind" in rewritten
    assert "shop.helper_fn(visit.id)" in rewritten
    assert "/* shop.visit */" in rewritten
    assert helpers.restore_ephemeral_schemas(rewritten, {"_pgdm_cs_0": "shop"}) == sql

    # pg_temp fallback rewrite preserves implicit alias and restores cleanly
    temp_sql = helpers.rewrite_to_pg_temp_helpers(
        "EXISTS (SELECT 1 FROM shop.visit WHERE visit.held = false)",
        {("shop", "visit"): "_pgdm_ch_0_visit"},
    )
    assert "FROM pg_temp._pgdm_ch_0_visit visit WHERE" in temp_sql
    deparsed = (
        "(EXISTS (SELECT 1 FROM pg_temp_4._pgdm_ch_0_visit visit WHERE (visit.held = false)))"
    )
    restored = helpers.restore_pg_temp_helpers(deparsed, {"_pgdm_ch_0_visit": ("shop", "visit")})
    assert restored == "(EXISTS (SELECT 1 FROM shop.visit WHERE (visit.held = false)))"

    # Explicit alias is not doubled in pg_temp fallback
    aliased_sql = helpers.rewrite_to_pg_temp_helpers(
        "EXISTS (SELECT 1 FROM shop.visit v WHERE v.held = false)",
        {("shop", "visit"): "_pgdm_ch_0_visit"},
    )
    assert "FROM pg_temp._pgdm_ch_0_visit v WHERE" in aliased_sql

    # canonicalize_snapshot_with_pg_report flags unformatted new tables so raw SQL is never hashed
    canon_mod._TABLE_CANON_CACHE.clear()
    try:
        tbl = pgdm.TableSnapshot(
            name="note",
            schema="shop",
            columns=(pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),),
            checks=(pgdm.CheckSnapshot(name="ck_id", expr_sql="id > 0"),),
        )
        dep_err = PostgresError(
            "missing type",
            fields=PgErrorFields(sqlstate="42704", message='type "custom_enum" does not exist'),
        )
        _, unformatted = await canon_mod.canonicalize_snapshot_with_pg_report(
            _CountingCanonPool(fail_exc=dep_err),
            pgdm.SchemaSnapshot(schema="shop", tables={"note": tbl}),
            existing_tables=frozenset(),
        )
        assert unformatted == ("note",)
    finally:
        canon_mod._TABLE_CANON_CACHE.clear()

    # Required extension check raises a crisp error when declared extension is missing
    upgrade_mod._check_required_extensions(("plpgsql", "btree_gist"), frozenset({"btree_gist"}))
    with pytest.raises(pgdm.MigrationError, match=r"Extension 'btree_gist' is not installed"):
        upgrade_mod._check_required_extensions(("plpgsql",), frozenset({"btree_gist"}))
    with pytest.raises(
        pgdm.MigrationError, match=r"Extensions 'btree_gist', 'pg_trgm' are not installed"
    ):
        upgrade_mod._check_required_extensions(("plpgsql",), frozenset({"btree_gist", "pg_trgm"}))


async def test_canon_fallback_stages_missing_extensions_and_temp_policy_stubs() -> None:
    canon_mod: Any = importlib.import_module("pgdorm.migrate._catalog._canon")
    canon_mod._TABLE_CANON_CACHE.clear()

    class _ExtAndSchemaFallbackTx(_StubTx):
        def __init__(
            self,
            *,
            deny_create_schema: bool,
            deny_create_ext: bool,
            fail_stub: bool = False,
            fail_policy: bool = False,
        ) -> None:
            super().__init__()
            self.ddls: list[str] = []
            self.deny_create_schema = deny_create_schema
            self.deny_create_ext = deny_create_ext
            self.fail_stub = fail_stub
            self.fail_policy = fail_policy
            self.pol_attempts = 0

        async def _execute_ddl(self, ddl: object) -> None:
            sql = str(getattr(ddl, "sql", ""))
            self.ddls.append(sql)
            if self.fail_stub and "_pgdm_ch_" in sql and "CREATE" in sql:
                raise PostgresError(
                    "stub fail", fields=PgErrorFields(sqlstate="42P01", message="stub fail")
                )
            if self.fail_policy and sql.startswith("CREATE POLICY"):
                raise PostgresError(
                    "pol fail", fields=PgErrorFields(sqlstate="42601", message="pol fail")
                )
            if self.deny_create_ext and "CREATE EXTENSION" in sql:
                raise PostgresError(
                    "permission denied",
                    fields=PgErrorFields(sqlstate="42501", message="permission denied"),
                )
            if self.deny_create_schema and "CREATE SCHEMA" in sql:
                raise PostgresError(
                    "permission denied",
                    fields=PgErrorFields(sqlstate="42501", message="permission denied"),
                )
            if "CREATE POLICY" in sql:
                self.pol_attempts += 1
                if self.pol_attempts == 1:
                    raise PostgresError(
                        "missing col",
                        fields=PgErrorFields(
                            sqlstate="42703", message="column visit.held does not exist"
                        ),
                    )

    class _Pool:
        def __init__(self, tx: _ExtAndSchemaFallbackTx) -> None:
            self.tx = tx

        def transaction(self, *, options: pgd.TxOptions | None = None) -> Any:
            tx = self.tx

            class _Ctx:
                async def __aenter__(self) -> _ExtAndSchemaFallbackTx:
                    return tx

                async def __aexit__(self, *_a: object) -> None:
                    return None

            return _Ctx()

    visit_tbl = pgdm.TableSnapshot(
        name="visit",
        schema="shop",
        columns=(
            pgdm.ColumnSnapshot(name="visit_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="held", pg_type="boolean"),
        ),
    )
    note_tbl = pgdm.TableSnapshot(
        name="note",
        schema="shop",
        columns=(
            pgdm.ColumnSnapshot(name="note_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="visit_id", pg_type="bigint"),
            pgdm.ColumnSnapshot(name="body", pg_type="text"),
        ),
        indexes=(
            pgdm.IndexSnapshot(
                name="ix_note_body",
                columns=("body",),
                using="gin",
                opclasses=("gin_trgm_ops",),
                where_sql="body <> ''",
            ),
        ),
        rls_enabled=True,
        policies=(
            pgdm.PolicySnapshot(
                name="pol_note",
                cmd=pgdm.enums.PolicyCmd.SELECT,
                using_sql=(
                    "EXISTS (SELECT 1 FROM shop.visit WHERE visit.held = false "
                    "AND visit.visit_id = note.visit_id)"
                ),
            ),
        ),
    )
    snap = pgdm.SchemaSnapshot(
        schema="shop",
        schemas=("shop",),
        tables={"visit": visit_tbl, "note": note_tbl},
        extensions=("pg_trgm",),
    )
    try:
        # 1. CREATE EXTENSION + ephemeral schema _pgdm_cs_0 both succeed
        tx_ok = _ExtAndSchemaFallbackTx(deny_create_schema=False, deny_create_ext=False)
        _, unfmt_ok = await canon_mod.canonicalize_snapshot_with_pg_report(
            _Pool(tx_ok), snap, installed_extensions=frozenset()
        )
        assert unfmt_ok == ()
        assert any("CREATE EXTENSION IF NOT EXISTS" in s and "pg_trgm" in s for s in tx_ok.ddls)
        assert any("_pgdm_cs_0" in s for s in tx_ok.ddls)
        assert any("_pgdm_cs_0.visit" in s for s in tx_ok.ddls if "CREATE POLICY" in s)

        # 2. When CREATE EXTENSION & CREATE SCHEMA are denied (42501), trgm index is skipped cleanly
        #    and policy falls back to pg_temp helper table
        canon_mod._TABLE_CANON_CACHE.clear()
        tx_denied = _ExtAndSchemaFallbackTx(deny_create_schema=True, deny_create_ext=True)
        _, unfmt_denied = await canon_mod.canonicalize_snapshot_with_pg_report(
            _Pool(tx_denied), snap, installed_extensions=frozenset()
        )
        assert unfmt_denied == ("note",)
        assert any("_pgdm_ch_" in s for s in tx_denied.ddls if "CREATE POLICY" in s)

        # 3. pg_temp stub failure and temp policy failure are recorded cleanly without crashing
        canon_mod._TABLE_CANON_CACHE.clear()
        tx_pol_fail = _ExtAndSchemaFallbackTx(
            deny_create_schema=True, deny_create_ext=True, fail_stub=True, fail_policy=True
        )
        failed: dict[str, str] = {}
        _, rev = await canon_mod._retry_failed_policies(
            tx_pol_fail,
            snap,
            [("note", "_pgdm_c_0", note_tbl.policies[0])],
            failed,
        )
        assert rev == {}
        assert "note" in failed

        # 4. _collect_fast_canon_ddls records unformatted table keys for unformatted indexes
        _, _, _, _, unf, _ = canon_mod._collect_fast_canon_ddls(snap, has_trgm=False)
        assert "note" in unf
    finally:
        canon_mod._TABLE_CANON_CACHE.clear()

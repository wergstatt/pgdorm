import asyncio
import uuid
from dataclasses import dataclass

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.migrate import CreateSchema, DropSchema, apply_ddl
from pgdorm.query import StageOptions
from pgdorm.runtime import DualPool, DualPoolStats, ExplainOptions, TxOptions, WireFlushInfo
from pgdorm.testing import PgContainerInfo, TestDB
from tests.integration.runtime.pgbouncer.schema import StageDeleteRows
from tests.test_support.dorm import Guest, Species, StageGuestFeed
from tests.test_support.onboarding import load_sql_schema


@dataclass(frozen=True, kw_only=True, slots=True)
class _DualNotifyEvent:
    code: str


async def test_transaction_pool_mode_guards_and_drop_staging(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
    )
    try:
        assert pool.pool_mode == "transaction"
        assert pool.prepared_statements is True

        # ON COMMIT DELETE ROWS relies on cross-tx session state -> fails loudly!
        with pytest.raises(ValueError, match=r"temp=OnCommit\.DROP"):
            async with pool.transaction() as tx:
                await tx.stage(
                    StageDeleteRows,
                    [StageDeleteRows(email="bad@dorm.test")],
                )

        with pytest.raises(ValueError, match=r"temp=OnCommit\.DROP"):
            async with pool.transaction() as tx, tx.pipeline() as pipe:
                pipe.stage(
                    StageDeleteRows,
                    [StageDeleteRows(email="bad@dorm.test")],
                )

        merge_stmt = (
            pgd.merge(Guest)
            .using(StageGuestFeed)
            .on(Guest.email)
            .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
            .when_not_matched_insert(
                email=StageGuestFeed.email,
                first_name=StageGuestFeed.first_name,
                last_name=StageGuestFeed.last_name,
                species_type_id=StageGuestFeed.species_type_id,
                peanut_points=StageGuestFeed.peanut_points,
            )
            .returning(pgd.fn.merge_action(), Guest.email, Guest.peanut_points)
            .tag("pgbouncer.merge_drop_stage")
        )

        # ON COMMIT DROP staging + MERGE runs cleanly in 1 RTT across consecutive txns
        async with (
            pool.trace() as tr1,
            pool.transaction() as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            pipe.stage(
                StageGuestFeed,
                [
                    StageGuestFeed(
                        email="l1@dorm.test",
                        first_name="L1",
                        last_name="Guest",
                        species_type_id=Species.SAVANNA,
                        peanut_points=100,
                    ),
                    StageGuestFeed(
                        email="l2@dorm.test",
                        first_name="L2",
                        last_name="Guest",
                        species_type_id=Species.SAVANNA,
                        peanut_points=200,
                    ),
                ],
                StageOptions(analyze=False),
            )
            h1 = pipe.add(merge_stmt)
        assert tr1.rtts == 1
        assert h1.all() == [("INSERT", "l1@dorm.test", 100), ("INSERT", "l2@dorm.test", 200)]

        async with (
            pool.trace() as tr2,
            pool.transaction() as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            pipe.stage(
                StageGuestFeed,
                [
                    StageGuestFeed(
                        email="l1@dorm.test",
                        first_name="L1",
                        last_name="Guest",
                        species_type_id=Species.SAVANNA,
                        peanut_points=150,
                    )
                ],
                StageOptions(analyze=False),
            )
            h2 = pipe.add(merge_stmt)
        assert tr2.rtts == 1
        assert h2.all() == [("UPDATE", "l1@dorm.test", 150)]

        q_select = (
            pgd.select(Guest).where(Guest.email == "l1@dorm.test").tag("pgbouncer.select_by_code")
        )
        assert (await pool.one(q_select)).peanut_points == 150

        from pgdorm.migrate import snapshot_from_tables

        plan_select = await pool.explain(q_select, ExplainOptions(disable_seqscan=True))
        email_uq = next(
            uq.name
            for uq in snapshot_from_tables(Guest, schema="desk").tables["guest"].unique_constraints
            if uq.columns == ("email",)
        )
        plan_select.assert_uses_index(email_uq)
    finally:
        await pool.close()


async def test_unnamed_prepared_statements_mode(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    try:
        assert pool.prepared_statements is False

        # 1-RTT transaction pipeline with RLS local_settings + INSERT + COMMIT using unnamed ""
        async with (
            pool.trace() as tr_ins,
            pool.transaction(TxOptions(local_settings={"app.tenant_id": "t-unnamed"})) as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            h = pipe.add(
                pgd.insert(Guest)
                .values(
                    Guest(
                        email="u1@dorm.test",
                        first_name="U1",
                        last_name="Guest",
                        peanut_points=77,
                    )
                )
                .returning(Guest)
            )
        assert tr_ins.rtts == 1
        assert h.one().peanut_points == 77

        # Repeated identical queries never cache named statements (`prepared_hit == False`)
        q = pgd.select(Guest).where(Guest.email == "u1@dorm.test")
        async with pool.trace() as tr_q:
            r1 = await pool.one(q)
            r2 = await pool.one(q)
        assert r1.peanut_points == 77
        assert r2.peanut_points == 77
        selects = [
            s for s in tr_q.statements if s.sql.startswith("SELECT") and "set_config" not in s.sql
        ]
        assert [s.prepared_hit for s in selects] == [False, False]
    finally:
        await pool.close()


async def test_unnamed_prepared_statements_custom_enum_and_domain_params(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    load_sql_schema(
        pg_db,
        pg_info,
        (
            "CREATE TYPE unnamed_mood AS ENUM ('calm', 'alert');"
            "CREATE DOMAIN unnamed_badge AS text CHECK (length(VALUE) >= 2);"
        ),
    )
    pool = await pgd.Pool.connect(
        pg_db.dsn,
        max_size=2,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    try:

        def build_query(mood: str, badge: str) -> pgt.Select[pgt.ResultRow]:
            return pgd.select_expr(
                pgd.cast(pgd.lit(mood, pg_type="unnamed_mood"), "unnamed_mood", returns=str),
                pgd.cast(pgd.lit(badge, pg_type="unnamed_badge"), "unnamed_badge", returns=str),
            )

        async with pool.trace() as tr:
            first = await pool.one(build_query("calm", "VIP"))
            second = await pool.one(build_query("alert", "STAFF"))
        assert first == ("calm", "VIP")
        assert second == ("alert", "STAFF")
        selects = [
            s for s in tr.statements if s.sql.startswith("SELECT") and "set_config" not in s.sql
        ]
        assert [s.prepared_hit for s in selects] == [False, False]
    finally:
        await pool.close()


@pytest.mark.pool_mode("transaction")
async def test_live_pgbouncer_multiplexing_and_rls_isolation(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    # Client pool (max_size=8) exceeds PgBouncer DEFAULT_POOL_SIZE=4 -> forces multiplexing!
    for use_prepared in (True, False):
        pool = await pgd.Pool.connect(
            dorm_db.dsn,
            max_size=8,
            pool_mode=pgd.enums.PoolMode.TRANSACTION,
            prepared_statements=use_prepared,
        )
        try:
            prefix = "prep" if use_prepared else "unnamed"

            async def worker(
                idx: int,
                *,
                active_pool: pgd.Pool = pool,
                tag: str = prefix,
            ) -> tuple[str, int]:
                tenant = f"tenant-{tag}-{idx}"
                async with active_pool.transaction(
                    TxOptions(local_settings={"app.tenant_id": tenant})
                ) as tx:
                    await tx.execute(
                        pgd.insert(Guest).values(
                            Guest(
                                email=f"{tag}-{idx}@dorm.test",
                                first_name=tag,
                                last_name=str(idx),
                                peanut_points=idx,
                            )
                        )
                    )
                    [(seen_tenant, pid)] = await tx.all(
                        pgd.select_expr(
                            pgd.func("current_setting", pgd.lit("app.tenant_id")),
                            pgd.func("pg_backend_pid"),
                        )
                    )
                    assert isinstance(pid, int)
                    return str(seen_tenant), pid

            results = await asyncio.gather(*(worker(i) for i in range(12)))
            expected_tenants = [f"tenant-{prefix}-{i}" for i in range(12)]
            assert [t for t, _ in results] == expected_tenants
            distinct_pids = {pid for _, pid in results}
            # PgBouncer DEFAULT_POOL_SIZE=4 serves all 12 concurrent txns over <= 4 PG backends
            assert 1 <= len(distinct_pids) <= 4
        finally:
            await pool.close()


async def test_multi_schema_search_path_direct_and_transaction(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pg_dsn = pg_db.dsn
    s1 = f"t_{uuid.uuid4().hex[:10]}_s1"
    s2 = f"t_{uuid.uuid4().hex[:10]}_s2"
    await apply_ddl(pg_db, CreateSchema(schema=s1), CreateSchema(schema=s2), schema=s1)
    try:
        load_sql_schema(
            pg_db,
            pg_info,
            (
                f"CREATE TABLE {s1}.sp_note_a (id bigint PRIMARY KEY);"
                f"CREATE TABLE {s2}.sp_note_b (id bigint PRIMARY KEY);"
            ),
        )

        direct_pool = await pgd.Pool.connect(
            pg_dsn, search_path=[s1, s2], pool_mode=pgd.enums.PoolMode.DIRECT
        )
        try:
            (schemas,) = await direct_pool.one(
                pgd.select_expr(pgd.cast(pgd.func("current_schemas", pgd.lit(False)), list[str]))
            )
            assert schemas == [s1, s2]
            (reg_a, reg_b) = await direct_pool.one(
                pgd.select_expr(
                    pgd.cast(pgd.func("to_regclass", pgd.lit("sp_note_a")), str),
                    pgd.cast(pgd.func("to_regclass", pgd.lit("sp_note_b")), str),
                )
            )
            assert reg_a == "sp_note_a"
            assert reg_b == "sp_note_b"
        finally:
            await direct_pool.close()

        tx_pool = await pgd.Pool.connect(
            pg_dsn, search_path=[s1, s2], pool_mode=pgd.enums.PoolMode.TRANSACTION
        )
        try:
            async with tx_pool.transaction() as tx:
                (schemas,) = await tx.one(
                    pgd.select_expr(
                        pgd.cast(pgd.func("current_schemas", pgd.lit(False)), list[str])
                    )
                )
                assert schemas == [s1, s2]
                (reg_a, reg_b) = await tx.one(
                    pgd.select_expr(
                        pgd.cast(pgd.func("to_regclass", pgd.lit("sp_note_a")), str),
                        pgd.cast(pgd.func("to_regclass", pgd.lit("sp_note_b")), str),
                    )
                )
                assert reg_a == "sp_note_a"
                assert reg_b == "sp_note_b"
        finally:
            await tx_pool.close()
    finally:
        await apply_ddl(
            pg_db,
            DropSchema(schema=s1, if_exists=True, cascade=True),
            DropSchema(schema=s2, if_exists=True, cascade=True),
            schema=s1,
        )


async def test_dual_pool_routes_tx_and_direct_and_cleans_up_on_partial_failure(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    db_name = dorm_db.dsn.rsplit("/", 1)[1]
    direct_dsn = (
        f"{pg_info.admin_dsn.rsplit('/', 1)[0]}/{db_name}" if pg_info.admin_dsn else dorm_db.dsn
    )

    # Partial connect failure (direct_dsn unreachable) closes tx_pool cleanly.
    with pytest.raises((OSError, RuntimeError)):
        await DualPool.connect(
            dorm_db.dsn,
            "postgresql://postgres:bad@127.0.0.1:1/nope",
            tx_max_size=2,
            direct_max_size=1,
            direct_config=pgd.PoolConfig(acquire_timeout=1.0),
        )

    flushes: list[WireFlushInfo] = []

    class _FlushSink:
        def on_flush(self, event: WireFlushInfo) -> None:
            flushes.append(event)

    async with await DualPool.connect(
        dorm_db.dsn,
        direct_dsn,
        tx_max_size=4,
        direct_max_size=2,
    ) as dual:
        assert dual.tx.pool_mode is pgd.enums.PoolMode.TRANSACTION
        assert dual.direct.pool_mode is pgd.enums.PoolMode.DIRECT

        dual.set_telemetry(_FlushSink())
        assert (
            await dual.execute(
                pgd.insert(Guest).values(
                    Guest(
                        email="dual@dorm.test",
                        first_name="Dual",
                        last_name="Pool",
                        peanut_points=42,
                    )
                )
            )
            == 1
        )
        got = await dual.one(pgd.select(Guest).where(Guest.email == "dual@dorm.test"))
        assert got.peanut_points == 42
        assert (
            await dual.one_or_none(pgd.select(Guest).where(Guest.email == "missing@dorm.test"))
            is None
        )
        assert len(await dual.all(pgd.select(Guest).where(Guest.email == "dual@dorm.test"))) == 1
        assert await dual.scalar(pgd.select(Guest).columns(Guest.peanut_points)) == 42
        assert await dual.scalars(pgd.select(Guest).columns(Guest.email)) == ["dual@dorm.test"]

        async with dual.transaction() as tx:
            assert await tx.scalar(pgd.lit(1)) == 1
        async with dual.transaction(read_only=True) as rtx:
            assert await rtx.scalar(pgd.lit(2)) == 2
        async with dual.read_transaction() as rtx2:
            assert await rtx2.scalar(pgd.lit(3)) == 3
        async with dual.pipeline() as pipe:
            h_cnt = pipe.scalar(pgd.select(Guest).columns(pgd.fn.count()))
        assert h_cnt.scalar() == 1

        scoped = dual.as_role(pgd.Role("postgres"))
        assert isinstance(scoped, pgd.ScopedPool)

        # LISTEN runs over the direct pool while NOTIFY runs over the tx pool!
        ch_raw = pgd.Channel(f"dual_raw_{uuid.uuid4().hex[:8]}")
        async with dual.listen(ch_raw) as listener:
            await dual.tx.notify(ch_raw, "hello-dual")
            note = await listener.recv(timeout=5.0)
            assert isinstance(note, pgd.runtime.Notification)
            assert note.payload == "hello-dual"

        ch_typed = pgd.Channel(f"dual_typed_{uuid.uuid4().hex[:8]}", _DualNotifyEvent)
        async with dual.listen(ch_typed) as typed_listener:
            await dual.tx.notify(ch_typed, _DualNotifyEvent(code="EV-1"))
            typed_note = await typed_listener.recv(timeout=5.0)
            assert isinstance(typed_note, pgd.runtime.Notification)
            assert typed_note.payload == _DualNotifyEvent(code="EV-1")

        # Direct pool supports ON COMMIT DELETE ROWS staging (blocked on tx pool).
        async with dual.direct.transaction() as dtx:
            await dtx.stage(
                StageDeleteRows,
                [StageDeleteRows(email="direct-stage@dorm.test")],
                StageOptions(analyze=False),
            )

        stats = dual.stats()
        assert isinstance(stats, DualPoolStats)
        assert stats.tx.queries_executed > 0
        assert stats.direct.connections_opened >= 1
        assert flushes

        dual.set_telemetry(None)
        dual.drain()


async def test_transaction_mode_prepared_statements_isolated_by_search_path(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    ext_schema = f"t_{uuid.uuid4().hex[:8]}_ext"
    s_a = f"t_{uuid.uuid4().hex[:8]}_a"
    s_b = f"t_{uuid.uuid4().hex[:8]}_b"
    await apply_ddl(
        pg_db,
        CreateSchema(schema=ext_schema),
        CreateSchema(schema=s_a),
        CreateSchema(schema=s_b),
        schema=s_a,
    )
    try:
        load_sql_schema(
            pg_db,
            pg_info,
            (
                f"CREATE EXTENSION IF NOT EXISTS citext WITH SCHEMA {ext_schema};"
                f"CREATE FUNCTION {s_a}.sp_tag() RETURNS text LANGUAGE sql AS $$ SELECT 'a' $$;"
                f"CREATE FUNCTION {s_b}.sp_tag() RETURNS text LANGUAGE sql AS $$ SELECT 'b' $$;"
            ),
        )
        ci_eq = pgd.select_expr(
            pgd.cast(pgd.lit("Ada@Example.COM"), f"{ext_schema}.citext", returns=str)
            == pgd.cast(pgd.lit("ada@example.com"), f"{ext_schema}.citext", returns=str)
        )
        fn_q = pgd.select_expr(pgd.func("sp_tag", returns=str))

        async with (
            await pgd.Pool.connect(
                pg_db.dsn,
                max_size=1,
                search_path=None,
                pool_mode=pgd.enums.PoolMode.TRANSACTION,
                prepared_statements=True,
            ) as default_pool,
            await pgd.Pool.connect(
                pg_db.dsn,
                max_size=1,
                search_path=["public", ext_schema],
                pool_mode=pgd.enums.PoolMode.TRANSACTION,
                prepared_statements=True,
            ) as ext_pool,
            await pgd.Pool.connect(
                pg_db.dsn,
                max_size=1,
                search_path=[s_a],
                pool_mode=pgd.enums.PoolMode.TRANSACTION,
                prepared_statements=True,
            ) as pool_a,
            await pgd.Pool.connect(
                pg_db.dsn,
                max_size=1,
                search_path=[s_b],
                pool_mode=pgd.enums.PoolMode.TRANSACTION,
                prepared_statements=True,
            ) as pool_b,
        ):
            # Prime prepared statement under default search_path (case-sensitive text `=`).
            async with default_pool.trace() as tr_default:
                assert await default_pool.scalar(ci_eq) is False
                assert await default_pool.scalar(ci_eq) is False
            default_selects = [
                s
                for s in tr_default.statements
                if s.sql.startswith("SELECT") and "set_config" not in s.sql
            ]
            assert len(default_selects) == 2
            assert "/* search_path:" not in default_selects[0].sql
            assert default_selects[1].prepared_hit is True

            # Pool with ext_schema on search_path resolves citext case-insensitive `=` cleanly
            # and still hits its own O(1) prepared statement cache on repeat calls.
            async with ext_pool.trace() as tr_ext:
                assert await ext_pool.scalar(ci_eq) is True
                assert await ext_pool.scalar(ci_eq) is True
            ext_selects = [
                s
                for s in tr_ext.statements
                if s.sql.startswith("SELECT") and "set_config" not in s.sql
            ]
            assert len(ext_selects) == 2
            assert f'/* search_path:"public", "{ext_schema}" */' in ext_selects[0].sql
            assert ext_selects[0].sql == ext_selects[1].sql
            assert ext_selects[1].prepared_hit is True

            # Two distinct non-empty search_path pools resolve unqualified functions independently
            # in both standalone and transactional execution.
            assert await pool_a.scalar(fn_q) == "a"
            assert await pool_b.scalar(fn_q) == "b"
            async with pool_a.transaction() as tx_a:
                assert await tx_a.scalar(fn_q) == "a"
            async with pool_b.transaction() as tx_b:
                assert await tx_b.scalar(fn_q) == "b"
    finally:
        await apply_ddl(
            pg_db,
            DropSchema(schema=ext_schema, if_exists=True, cascade=True),
            DropSchema(schema=s_a, if_exists=True, cascade=True),
            DropSchema(schema=s_b, if_exists=True, cascade=True),
            schema=s_a,
        )


@pytest.mark.pool_mode("transaction")
async def test_listen_detects_transaction_pooler_with_default_pool_mode(
    dorm_db: TestDB,
) -> None:
    # Connecting through PgBouncer transaction mode WITHOUT setting pool_mode=TRANSACTION:
    # listen() compares handshake BackendKeyData PID vs pg_backend_pid() in 1 RTT and fails fast.
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=2)
    ch = pgd.Channel("pgbouncer_detect_ch")
    try:
        with pytest.raises(RuntimeError, match="DualPool"):
            async with pool.listen(ch):
                pass
    finally:
        await pool.close()

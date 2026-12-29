import pytest

import pgdorm as pgd
from pgdorm.runtime import ExplainOptions, TxOptions
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region, StageGuestFeed

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_read_pool_json_enforces_read_only_transaction(
    dorm_db: TestDB,
) -> None:
    ro = dorm_db.read_only()
    write_stmt = (
        pgd.insert(Region)
        .values(Region(code="RO-WR", name="ReadPoolWrite"))
        .returning(Region.region_id, Region.code)
    )

    with pytest.raises(pgd.errors.ReadOnlyTransactionError) as exc_info:
        await ro.json(write_stmt)  # ty: ignore[invalid-argument-type]
    assert exc_info.value.sqlstate == "25006"

    persisted = await dorm_db.one_or_none(pgd.select(Region).where(Region.code == "RO-WR"))
    assert persisted is None


async def test_read_pool_explain_analyze_rejects_dml_mutations(
    dorm_db: TestDB,
) -> None:
    ro = dorm_db.read_only()
    before = await dorm_db.insert(Region(code="SEQ-A", name="Before"))

    with pytest.raises(pgd.errors.ReadOnlyTransactionError) as exc_info:
        await ro.explain(
            pgd.insert(Region).values(Region(code="SEQ-RO", name="ExplainWrite")),  # ty: ignore[invalid-argument-type]
            ExplainOptions(analyze=True),
        )
    assert exc_info.value.sqlstate == "25006"

    after = await dorm_db.insert(Region(code="SEQ-B", name="After"))
    assert after.region_id == before.region_id + 1


async def test_read_pool_stream_releases_connection_on_sql_error(
    dorm_db: TestDB,
) -> None:
    pool = await pgd.Pool.connect(
        dorm_db.dsn, max_size=1, config=pgd.PoolConfig(acquire_timeout=0.3)
    )
    try:
        ro = pool.read_only()
        stream = ro.stream(pgd.select_expr(pgd.lit(1) / pgd.lit(0)))
        try:
            with pytest.raises(pgd.errors.PostgresError) as err_info:
                async for _ in stream:
                    pass
            assert err_info.value.sqlstate == "22012"

            assert pool.stats().connections_in_use == 0
            assert await ro.one(pgd.select_expr(pgd.lit(1))) == (1,)
        finally:
            await stream.aclose()
    finally:
        await pool.close()


async def test_transaction_lifecycle_guards_and_typed_local_settings(
    dorm_db: TestDB,
) -> None:
    dorm_id_setting = pgd.setting("app.dormitory_id", int)
    label_setting = pgd.setting("app.label", str)
    flag_setting = pgd.setting("app.strict_mode", bool)

    # 1. Typed Setting[T] local_settings across Pool.transaction, Pool.read_transaction, ReadPool
    async with dorm_db.transaction(
        TxOptions(
            local_settings={
                dorm_id_setting: 42,
                label_setting: "lisbon",
                flag_setting: True,
                "app.raw_key": "ok",
            }
        )
    ) as tx:
        got = await tx.one(
            pgd.select_expr(
                dorm_id_setting.current(missing_ok=False),
                label_setting.current(missing_ok=False),
                flag_setting.current(missing_ok=False),
            )
        )
        assert got == (42, "lisbon", True)

    async with dorm_db.read_transaction(TxOptions(local_settings={dorm_id_setting: 99})) as rtx:
        assert await rtx.one(pgd.select_expr(dorm_id_setting.current(missing_ok=False))) == (99,)

    ro = dorm_db.read_only()
    async with ro.read_transaction(TxOptions(local_settings={dorm_id_setting: 101})) as ro_tx:
        assert await ro_tx.one(pgd.select_expr(dorm_id_setting.current(missing_ok=False))) == (101,)

    # 2. pipeline(commit=True) forbidden inside active savepoint(), allowed after exit
    async with dorm_db.transaction() as tx:
        async with tx.savepoint():
            with pytest.raises(RuntimeError, match=r"pipeline\(commit=True\) inside an active"):
                async with tx.pipeline(commit=True):
                    pass  # pragma: no cover
            # Non-committing pipeline inside savepoint works cleanly
            async with tx.pipeline() as pipe:
                h = pipe.add(pgd.select_expr(pgd.lit(1)))
            assert h.one() == (1,)

        # After savepoint exits, pipeline(commit=True) succeeds and closes tx
        async with tx.pipeline(commit=True) as pipe:
            h2 = pipe.add(pgd.select_expr(pgd.lit(2)))
        assert h2.one() == (2,)

        # Subsequent lock(), stage(), and savepoint() fail closed via _ensure_open()
        with pytest.raises(RuntimeError, match="already committed"):
            await tx.lock(Region, mode=pgd.enums.TableLockMode.SHARE)
        with pytest.raises(RuntimeError, match="already committed"):
            await tx.stage(StageGuestFeed, [])
        with pytest.raises(RuntimeError, match="already committed"):
            async with tx.savepoint():
                pass  # pragma: no cover

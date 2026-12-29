"""Live integration tests for transaction lifecycle, timeouts, and cancellation safety."""

from collections.abc import Awaitable, Callable

import pytest

import pgdorm as pgd
from pgdorm.runtime import TxOptions
from pgdorm.testing import TestDB
from schema.core import StageRegionDepth
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def _fail_via_all(tx: pgd.Transaction) -> None:
    await tx.all(pgd.select(Region).where(Region.region_id == 2**70))


async def _fail_via_execute(tx: pgd.Transaction) -> None:
    await tx.execute(pgd.delete(Region).where(Region.region_id == 2**70))


async def _fail_via_pipeline(tx: pgd.Transaction) -> None:
    async with tx.pipeline() as pipe:
        pipe.add(pgd.select(Region).where(Region.region_id == 2**70))


async def _fail_via_stream(tx: pgd.Transaction) -> None:
    async for _ in tx.stream(pgd.select(Region).where(Region.region_id == 2**70)):
        pass


async def _fail_via_explain(tx: pgd.Transaction) -> None:
    await tx.explain(pgd.select(Region).where(Region.region_id == 2**70))


async def _fail_via_copy_in(tx: pgd.Transaction) -> None:
    await tx.copy_in(Region, [Region(region_id=2**70, code="OVF", name="overflow")])


async def _fail_via_set_local(tx: pgd.Transaction) -> None:
    await tx.set_local("role", "postgres")


async def _fail_via_iterate_keyed(tx: pgd.Transaction) -> None:
    seed = (
        pgd.select(Region)
        .columns(Region.region_id, pgd.lit(0).alias("depth"))
        .where(Region.region_id == 2**70)
    )
    await tx.iterate_keyed(
        StageRegionDepth,
        seed=seed,
        step=lambda t: pgd.delete(t).where(t.region_id == 0),
        max_rounds=1,
    )


async def _fail_via_savepoint_inner(tx: pgd.Transaction) -> None:
    async with tx.savepoint():
        await tx.all(pgd.select(Region).where(Region.region_id == 2**70))


async def _fail_via_savepoint_limit(tx: pgd.Transaction) -> None:
    async with tx.savepoint():
        pass


@pytest.mark.parametrize(
    ("code", "starter", "options"),
    [
        ("RB-ALL", _fail_via_all, None),
        ("RB-EXEC", _fail_via_execute, None),
        ("RB-PIPE", _fail_via_pipeline, None),
        ("RB-STRM", _fail_via_stream, None),
        ("RB-EXPL", _fail_via_explain, None),
        ("RB-COPY", _fail_via_copy_in, None),
        ("RB-SETL", _fail_via_set_local, None),
        ("RB-KEYD", _fail_via_iterate_keyed, None),
        ("RB-SPIN", _fail_via_savepoint_inner, None),
        ("RB-SPLM", _fail_via_savepoint_limit, TxOptions(max_savepoints=0)),
    ],
)
async def test_tx_rollback_holds_after_client_side_rejected_first_statement(
    dorm_db: TestDB,
    code: str,
    starter: Callable[[pgd.Transaction], Awaitable[None]],
    options: TxOptions | None,
) -> None:
    """A client-side rejected first statement never leaves subsequent tx writes in autocommit."""
    async def _run_and_rollback() -> None:
        async with dorm_db.transaction(options) as tx:
            with pytest.raises((OverflowError, ValueError, TypeError, pgd.errors.PgdormError)):
                await starter(tx)
            await tx.execute(pgd.insert(Region).values(Region(code=code, name=code)))
            raise RuntimeError("force rollback")

    with pytest.raises(RuntimeError, match="force rollback"):
        await _run_and_rollback()

    surviving = await dorm_db.all(pgd.select(Region).where(Region.code == code))
    assert surviving == []

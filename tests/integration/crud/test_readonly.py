import json
from typing import Any

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Guest
from tests.test_support.factories import seed_lisbon


async def test_readonly_pool_and_transaction_capabilities(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    _dorm, _rooms, guests = await seed_lisbon(dorm_db)
    first_guest = guests[0]

    ro = dorm_db.read_only()
    assert isinstance(ro, pgt.ReadPool)
    assert not isinstance(ro, pg.Pool)
    assert isinstance(dorm_db, pgt.ReadPool)

    # ReadPool fuses `BEGIN READ ONLY` + query + `COMMIT` in 1 single RTT.
    stmt = pg.select(Guest).order_by(Guest.guest_id.asc()).tag("ro.list_guests")
    async with ro.trace() as tr:
        rows = await ro.all(stmt)
    assert [r.first_name for r in rows] == ["Jumbo", "Pip", "Bram", "Koko"]
    assert tr.rtts == 1

    # ReadPool supports json(), json_one(), arrow(), one_or_none(), explain(), and non-closing exit.
    raw_json = await ro.json(stmt)
    assert len(json.loads(raw_json)) == 4
    one_stmt = pg.select(Guest).where(Guest.email == first_guest.email).tag("ro.one_guest")
    raw_one = await ro.json_one(one_stmt)
    assert json.loads(raw_one)["first_name"] == "Jumbo"
    arrow_stream = await ro.arrow(stmt)
    assert hasattr(arrow_stream, "__arrow_c_stream__")
    ro_copy = await ro.copy_to_arrow(stmt)
    assert ro_copy.num_rows == 4
    assert await ro.one_or_none(pg.select(Guest).where(Guest.email == "nobody@dorm.io")) is None
    assert (await ro.one_or_none(one_stmt)) is not None
    with pytest.raises(LookupError, match="at most 1"):
        await ro.one_or_none(stmt)
    with pytest.raises(LookupError, match="exactly 1"):
        await ro.one(stmt)
    plan = await ro.explain(stmt, disable_seqscan=False)
    assert plan.summary()
    async with ro:
        found = await ro.one(one_stmt)
        assert found.peanut_points == 120
    # Exiting a borrowed ReadPool view must NOT close the parent Pool.
    assert len(await dorm_db.all(stmt)) == 4

    # Standalone ReadPool.connect() owns and closes its own connection pool.
    async with await pgt.ReadPool.connect(
        dorm_db.dsn,
        max_size=2,
        search_path=dorm_db.schema,
        pool_mode=pg_info.pool_mode,
    ) as standalone_ro:
        assert len(await standalone_ro.all(stmt)) == 4

    # `pool.transaction(read_only=True)` and `pool.read_transaction()` yield ReadTransaction.
    async with dorm_db.transaction(read_only=True) as rtx:
        assert isinstance(rtx, pgt.ReadTransaction)
        assert not isinstance(rtx, pg.Transaction)
        assert len(await rtx.all(stmt)) == 4
        assert json.loads(await rtx.json_one(one_stmt))["peanut_points"] == 120
        assert hasattr(await rtx.arrow(stmt), "__arrow_c_stream__")
        assert (await rtx.one_or_none(one_stmt)) is not None
        with pytest.raises(LookupError, match="at most 1"):
            await rtx.one_or_none(stmt)
        with pytest.raises(LookupError, match="exactly 1"):
            await rtx.one(stmt)

    # ReadTransaction rolls back cleanly if caller raises inside `read_transaction()`
    async def _abort_ro() -> None:
        async with ro.read_transaction() as rtx_abort:
            await rtx_abort.all(stmt)
            raise RuntimeError("ro-abort")

    with pytest.raises(RuntimeError, match="ro-abort"):
        await _abort_ro()

    sneaky_delete: Any = pg.delete(Guest).where(Guest.guest_id == first_guest.guest_id)
    async with ro.read_transaction() as rtx2:
        assert isinstance(rtx2, pgt.ReadTransaction)
        with pytest.raises(pg.PostgresError) as exc_info:
            await rtx2.all(sneaky_delete)
        assert exc_info.value.sqlstate == "25006"

    with pytest.raises(pg.PostgresError) as exc_info2:
        await ro.all(sneaky_delete)
    assert exc_info2.value.sqlstate == "25006"

    # Write Transaction exposes typed DML with normal rollback/commit semantics.
    async def _abort_rw() -> None:
        async with dorm_db.transaction() as tx:
            assert isinstance(tx, pg.Transaction)
            assert isinstance(tx, pgt.ReadTransaction)
            await tx.execute(
                pg.insert(Guest).values(
                    Guest(email="rollback@dorm.io", first_name="Roll", last_name="Back")
                )
            )
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        await _abort_rw()
    assert len(await ro.all(stmt)) == 4

    async with dorm_db.transaction() as tx:
        await tx.execute(
            pg.insert(Guest).values(
                Guest(email="commit@dorm.io", first_name="Com", last_name="Mit")
            )
        )
    assert len(await ro.all(stmt)) == 5

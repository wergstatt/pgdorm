"""Static typing verification for Transaction, Wavefront Pipeline, and currval."""

from __future__ import annotations

from decimal import Decimal
from typing import assert_type

import pgdorm as pg
from tests.pipelining.schema import Account, LedgerEntry


async def verify_transaction_and_pipeline_types(pool: pg.Pool) -> None:
    ref = pg.currval(Account.id)
    assert_type(ref, int)

    async with pool.transaction(
        isolation="serializable",
        local_settings={"app.tenant_id": "acme"},
        max_savepoints=64,
    ) as tx:
        assert_type(tx, pg.Transaction)

        async with tx.pipeline(commit=True) as pipe:
            h_acc = pipe.add(
                pg.insert(Account)
                .values(Account(tenant_id="acme", code="A1", name="Main"))
                .returning(Account)
            )
            assert_type(h_acc, pg.PipeHandle[Account])

            h_led = pipe.add(
                pg.insert(LedgerEntry)
                .values(
                    LedgerEntry(
                        account_id=pg.currval(Account.id),
                        amount=Decimal("10.00"),
                        memo="init",
                    )
                )
                .returning(LedgerEntry)
            )
            assert_type(h_led, pg.PipeHandle[LedgerEntry])

        acc = h_acc.one()
        assert_type(acc, Account)
        entries = h_led.all()
        assert_type(entries, list[LedgerEntry])

        async with tx.savepoint() as sp_name:
            assert_type(sp_name, str)

    async def work(tx: pg.Transaction) -> list[Account]:
        return await tx.all(pg.select(Account))

    result = await pool.retry_transaction(work, max_attempts=3)
    assert_type(result, list[Account])

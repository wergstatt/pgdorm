import pgdorm as pg
from tests.readonly.schema import LedgerItem


async def read_helper(db: pg.ReadPool) -> list[LedgerItem]:
    rows: list[LedgerItem] = await db.all(pg.select(LedgerItem))
    raw_json: bytes = await db.json(pg.select(LedgerItem))
    async with db.read_transaction() as rtx:
        first: LedgerItem | None = await rtx.one_or_none(
            pg.select(LedgerItem).where(LedgerItem.ledger_item_id == 1)
        )
        _ = (raw_json, first)
    return rows


async def write_helper(pool: pg.Pool) -> None:
    ro: pg.ReadPool = pool.read_only()
    _ = await read_helper(ro)
    _ = await read_helper(pool)

    async with pool.transaction(read_only=True) as rtx:
        check_rtx: pg.ReadTransaction = rtx
        _ = await check_rtx.all(pg.select(LedgerItem))

    async with pool.transaction() as tx:
        check_tx: pg.Transaction = tx
        await check_tx.execute_raw(t"SELECT 1")
        _ = await check_tx.all(
            pg.insert(LedgerItem).values(LedgerItem(label="ok", amount=10)).returning(LedgerItem)
        )

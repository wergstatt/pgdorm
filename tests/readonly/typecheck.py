import pgdorm as pg
from tests.readonly.schema import LedgerItem


async def read_helper(db: pg.ReadPool) -> list[LedgerItem]:
    rows: list[LedgerItem] = await db.all(pg.select(LedgerItem))
    raw_json: bytes = await db.json(pg.select(LedgerItem))
    pq_read = pg.prepare(lambda lid: pg.select(LedgerItem).where(LedgerItem.ledger_item_id == lid))
    prepared_rows: list[LedgerItem] = await db.all(pq_read.bind(1))
    async with db.read_transaction() as rtx:
        first: LedgerItem | None = await rtx.one_or_none(
            pg.select(LedgerItem).where(LedgerItem.ledger_item_id == 1)
        )
        _ = (raw_json, first, prepared_rows)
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
        _ = await check_tx.all(
            pg.insert(LedgerItem).values(LedgerItem(label="ok", amount=10)).returning(LedgerItem)
        )

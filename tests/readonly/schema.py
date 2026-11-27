import pgdorm as pg


class LedgerItem(pg.Table):
    ledger_item_id: pg.Col[int] = pg.pk(default=pg.identity())
    label: pg.Col[str]
    amount: pg.Col[int] = pg.col(default=0)

import pgdorm as pg
from pgdorm import Col


class LedgerEntry(pg.Table):
    ledger_entry_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col(unique=True)
    amount: Col[int] = pg.col()


class StageLedgerDrop(pg.Table, temp=True, on_commit="drop"):
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col()
    amount: Col[int] = pg.col()


class StageLedgerDelete(pg.Table, temp=True, on_commit="delete_rows"):
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col()
    amount: Col[int] = pg.col()


LedgerStageDrop = StageLedgerDrop
LedgerStageDelete = StageLedgerDelete

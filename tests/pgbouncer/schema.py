import pgdorm as pg
from pgdorm import Col


class LedgerEntry(pg.Table, name="ledger_entries"):
    id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col(unique=True)
    amount: Col[int] = pg.col()


class LedgerStageDrop(pg.Table, name="stage_ledger_drop", temp=True, on_commit="drop"):
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col()
    amount: Col[int] = pg.col()


class LedgerStageDelete(pg.Table, name="stage_ledger_delete", temp=True, on_commit="delete_rows"):
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col()
    amount: Col[int] = pg.col()

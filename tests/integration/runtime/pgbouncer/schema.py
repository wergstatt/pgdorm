import pgdorm as pg
from pgdorm import Col


class LedgerEntry(pg.Table, schema="public"):
    ledger_entry_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col(unique=True)
    amount: Col[int] = pg.col()


class StageLedgerDrop(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col()
    amount: Col[int] = pg.col()


class StageLedgerDelete(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DELETE_ROWS):
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col()
    amount: Col[int] = pg.col()


class TenantItem(pg.Table, schema="public"):
    tenant_item_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)


class SharedCatalog(pg.Table, schema="public"):
    shared_catalog_id: Col[int] = pg.pk(default=pg.identity())
    name: Col[str] = pg.col()


LedgerStageDrop = StageLedgerDrop
LedgerStageDelete = StageLedgerDelete

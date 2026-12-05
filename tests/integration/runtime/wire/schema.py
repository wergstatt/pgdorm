import pgdorm as pg
from pgdorm import Col


class Account(pg.Table, schema="public"):
    account_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    balance: Col[int] = pg.col(default=0)


class Transfer(pg.Table, schema="public"):
    transfer_id: Col[int] = pg.pk(default=pg.identity())
    from_account_id: Col[int] = pg.fk(Account.account_id, on_delete=pg.enums.OnDelete.NO_ACTION)
    to_account_id: Col[int] = pg.fk(Account.account_id, on_delete=pg.enums.OnDelete.NO_ACTION)
    amount: Col[int] = pg.col()


class StageTransfer(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DELETE_ROWS):
    code: Col[str] = pg.col()
    delta: Col[int] = pg.col()

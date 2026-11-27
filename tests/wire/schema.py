import pgdorm as pg
from pgdorm import Col


class Account(pg.Table):
    account_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    balance: Col[int] = pg.col(default=0)


class Transfer(pg.Table):
    transfer_id: Col[int] = pg.pk(default=pg.identity())
    from_account_id: Col[int] = pg.fk(Account.account_id)
    to_account_id: Col[int] = pg.fk(Account.account_id)
    amount: Col[int] = pg.col()


class StageTransfer(pg.Table, name="stage_transfer", temp=True, on_commit="delete_rows"):
    code: Col[str] = pg.col()
    delta: Col[int] = pg.col()

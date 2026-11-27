import pgdorm as pg
from tests.migrations.schema import Account, AccountV2, Order, OrderStatusType


async def _backfill_nickname(tx: pg.Transaction) -> None:
    await tx.execute(pg.update(AccountV2).set(nickname="member").where(AccountV2.account_id > 0))


class M0001Sample(pg.Migration):
    version = "0001"
    name = "sample_ops"
    ops = (
        pg.add_column(AccountV2.nickname),
        pg.set_not_null(Account.full_name),
        pg.drop_not_null(Account.full_name),
        pg.rename_column(Account, old="full_name", new="display_name"),
        pg.create_index(Order, Order.account_id, Order.amount),
        pg.add_unique(Account, Account.email),
        pg.add_check(Order, name="chk_amt", expr_sql="amount >= 0"),
        pg.sync_type_table(OrderStatusType),
        pg.RunPython(name="backfill_nickname", fn=_backfill_nickname),
        pg.RunSql(sql=t"ANALYZE {Account}", description="analyze account"),
    )


async def check_migrator_types(pool: pg.Pool) -> None:
    app = pg.MigrationApp(
        tables=(OrderStatusType, Account, Order),
        migrations=(M0001Sample,),
    )
    migrator = pg.Migrator(pool, tables=app.tables)
    snap: pg.SchemaSnapshot = await migrator.introspect()
    report: pg.DriftReport = await migrator.drift()
    plan: pg.MigrationPlan = await migrator.plan()
    rendered: str = migrator.render_python(plan)
    synced: pg.MigrationSummary | None = await migrator.sync()
    applied: list[pg.MigrationSummary] = await migrator.upgrade(app.migrations)
    hist: list[pg.MigrationSummary] = await migrator.history()
    steps: list[pg.StepSummary] = await migrator.steps()
    events: list[pg.EventSummary] = await migrator.events()
    _ = (snap, report, rendered, synced, applied, hist, steps, events)

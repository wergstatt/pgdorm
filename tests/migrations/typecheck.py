import pgdorm as pg
from tests.migrations.schema import Account, AccountV2, Order, OrderStatusType


async def _backfill_nickname(tx: pg.Transaction) -> None:
    await tx.execute(pg.update(AccountV2).set(nickname="member").where(AccountV2.account_id > 0))


SAMPLE_MIGRATION = pg.Migration(
    version="0001",
    name="sample_ops",
    ops=(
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
    ),
)


async def check_functional_dop_types(pool: pg.Pool, ro: pg.ReadPool) -> None:
    app = pg.MigrationApp(
        tables=(OrderStatusType, Account, Order),
        migrations=(SAMPLE_MIGRATION,),
    )
    snap: pg.SchemaSnapshot = await pg.introspect_schema(pool, "public")
    report: pg.DriftReport = await pg.check_drift(pool, tables=app.tables)
    plan: pg.MigrationPlan = await pg.plan_migration(pool, app.tables)
    rendered: str = pg.render_python_migration(plan)
    synced: pg.MigrationRecord | None = await pg.sync_schema(pool, app.tables)
    applied: list[pg.MigrationRecord] = await pg.upgrade_schema(pool, app.migrations)
    hist: list[pg.MigrationRecord] = await pg.migration_history(pool)
    steps: list[pg.MigrationStepRecord] = await pg.migration_steps(pool)
    events: list[pg.MigrationEventRecord] = await pg.migration_events(pool)
    audit: list[pg.CliInvocationRecord] = await pg.cli_audit_log(pool)
    links: list[pg.CliInvocationMigration] = await ro.all(pg.select(pg.CliInvocationMigration))

    # Read-only pg_catalog ORM queries & typed pg.func() work cleanly on ReadPool too!
    namespaces: list[pg.PgNamespace] = await ro.all(pg.select(pg.PgNamespace))
    classes: list[pg.PgClass] = await ro.all(pg.select(pg.PgClass).join(pg.PgNamespace))
    defs = await ro.all(
        pg.select(pg.PgAttrdef).columns(
            pg.PgAttrdef.adrelid,
            pg.func("pg_catalog.pg_get_expr", pg.PgAttrdef.adbin, pg.PgAttrdef.adrelid),
        )
    )
    async with pool.transaction() as tx:
        await tx.advisory_xact_lock("pgdorm:typecheck")
    _ = (
        snap,
        report,
        rendered,
        synced,
        applied,
        hist,
        steps,
        events,
        audit,
        links,
        namespaces,
        classes,
        defs,
    )

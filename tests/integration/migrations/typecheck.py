import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
import pgdorm.migrate._exec as pgm_exec
from pgdorm import typing as pgt
from tests.integration.migrations.schema import Account, AccountV2, Order, OrderStatusType


async def _backfill_nickname(tx: pg.Transaction) -> None:
    await tx.execute(pg.update(AccountV2).set(nickname="member").where(AccountV2.account_id > 0))


SAMPLE_MIGRATION = pgm.Migration(
    version="20261203_aaaaaa",
    title="sample_ops",
    ops=(
        pgm.AddColumn(
            table="account",
            column=pgm.ColumnSnapshot(name="nickname", pg_type="text", nullable=True),
        ),
        pgm.SetNotNull(table="account", column="full_name"),
        pgm.DropNotNull(table="account", column="full_name"),
        pgm.RenameColumn(table="account", old_name="full_name", new_name="display_name"),
        pgm.CreateIndex(
            table="order",
            index=pgm.IndexSnapshot(name="ix_order_acct_amt", columns=("account_id", "amount")),
        ),
        pgm.AddUnique(
            table="account",
            unique=pgm.UniqueSnapshot(name="uq_account_email", columns=("email",)),
        ),
        pgm.AddCheck(
            table="order",
            check=pgm.CheckSnapshot(name="chk_amt", expr_sql="amount >= 0"),
        ),
        pgm.SyncTypeTable(
            table="order_status_type",
            pk_column="order_status_type_id",
            pk_pg_type="integer",
            seeds=(("1", "pending"), ("2", "paid")),
        ),
        pgm.AnalyzeTable(table="account"),
        pgm.RunPython(name="backfill_nickname", fn=_backfill_nickname),
    ),
)


async def check_functional_dop_types(pool: pg.Pool, ro: pgt.ReadPool) -> None:
    app = pgm.MigrationApp(
        schemas=("public",),
        tables=(OrderStatusType, Account, Order),
        migrations=(SAMPLE_MIGRATION,),
    )
    snap: pgm.SchemaSnapshot = await pgm.introspect_schema(pool, "public")
    report: pgm.DriftReport = await pgm.check_drift(pool, tables=app.tables)
    plan: pgm.MigrationPlan = await pgm.plan_migration(pool, app.tables)
    rendered: str = pgm.render_python_migration(plan)
    synced: pgm.MigrationRecord | None = await pgm.sync_schema(pool, app.tables, title="sync")
    applied: list[pgm.MigrationRecord] = await pgm.upgrade_schema(pool, app.migrations)
    hist: list[pgm.MigrationRecord] = await pgm.migration_history(pool)
    steps: list[pgm_exec.MigrationStepRecord] = await pgm.migration_steps(pool)
    events: list[pgm_exec.MigrationEventRecord] = await pgm.migration_events(pool)

    # Read-only pg_catalog ORM queries & typed pg.func() work cleanly on ReadPool too!
    namespaces: list[pgm.PgNamespace] = await ro.all(pg.select(pgm.PgNamespace))
    classes: list[pgm.PgClass] = await ro.all(pg.select(pgm.PgClass).join(pgm.PgNamespace))
    defs = await ro.all(
        pg.select(pgm_catalog.PgAttrdef).columns(
            pgm_catalog.PgAttrdef.adrelid,
            pg.func(
                "pg_catalog.pg_get_expr", pgm_catalog.PgAttrdef.adbin, pgm_catalog.PgAttrdef.adrelid
            ),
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
        namespaces,
        classes,
        defs,
    )

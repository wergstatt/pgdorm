import asyncio
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import Enum, IntEnum
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    normalize_sql_for_docs,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.migrations.schema import (
    Account,
    AccountV2,
    AuditLog,
    Order,
    OrderStatus,
    OrderStatusType,
    OrderStatusTypeV2,
    OrderV2,
    RoomBooking,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


# ---------------------------------------------------------------------------
# Scenarios 1 & 2: Zero-file sync_schema(), 0-op idempotency, online v1->v2
# ---------------------------------------------------------------------------


async def test_sync_lifecycle_idempotency_and_online_v2_evolution(
    pg_db: TestDB,
    pg_snapshot: Any,
    request: pytest.FixtureRequest,
) -> None:
    v1_tables = (OrderStatusType, Account, Order, RoomBooking)

    plan_v1 = await pgm.plan_migration(pg_db, v1_tables, name="initial", version="0001_initial")
    assert not plan_v1.is_empty
    assert not plan_v1.hazards

    rec1 = await pgm.sync_schema(pg_db, v1_tables, name="initial", version="0001_initial")
    assert isinstance(rec1, pgm.MigrationRecord)
    assert rec1.migration_status_id is pgm.MigrationStatusEnum.APPLIED
    assert rec1.migration_mode_id is pgm.MigrationModeEnum.SYNC

    # Golden rule of diffing: immediate re-plan after sync must yield 0 ops!
    replan = await pgm.plan_migration(pg_db, v1_tables)
    assert replan.ops == ()
    assert await pgm.sync_schema(pg_db, v1_tables) is None
    assert (await pgm.check_drift(pg_db, tables=v1_tables)).in_sync

    # Verify normalized `_pgdorm` ORM models return real slotted pg.Table rows directly!
    steps_v1 = await pgm.migration_steps(pg_db, migration_id=rec1.migration_id)
    events_v1 = await pgm.migration_events(pg_db, migration_id=rec1.migration_id)
    assert len(steps_v1) == len(plan_v1.steps)
    assert all(isinstance(s, pgm.MigrationStepRecord) for s in steps_v1)
    assert all(s.migration_status_id is pgm.MigrationStatusEnum.APPLIED for s in steps_v1)
    assert all(isinstance(e, pgm.MigrationEventRecord) for e in events_v1)
    assert events_v1[0].migration_event_type_id is pgm.MigrationEventTypeEnum.START
    assert events_v1[-1].migration_event_type_id is pgm.MigrationEventTypeEnum.COMPLETE

    # Direct ORM JOIN across `_pgdorm` tables works out of the box!
    joined = await pg_db.all(
        pg.select(pgm.MigrationStepRecord)
        .columns(pgm.MigrationStepRecord.op_kind, pgm.LockModeType.code, pgm.HazardLevelType.code)
        .join(pgm.LockModeType)
        .join(pgm.HazardLevelType)
        .where(pgm.MigrationStepRecord.migration_id == rec1.migration_id)
    )
    assert len(joined) == len(plan_v1.steps)

    # Self-hosted `_pgdorm` schema is itself 0-op idempotent & introspects in 2 pipelined RTTs!
    await pgm.ensure_pgdorm_schema(pg_db)
    async with pg_db.trace() as tr_introspect:
        pgdorm_live = await pgm.introspect_schema(
            pg_db,
            pgm.PGDORM_SCHEMA,
            type_tables=tuple(t for t in pgm.PGDORM_LEDGER_TABLES if t.__pg_is_type_table__),
        )
    assert tr_introspect.rtts == 2
    pgdorm_desired = pgm.snapshot_from_tables(*pgm.PGDORM_LEDGER_TABLES, schema=pgm.PGDORM_SCHEMA)
    assert pgm.diff_snapshots(pgdorm_live, pgdorm_desired) == ()

    # Seed v1 rows to prove additive online evolution preserves data.
    acc = await pg_db.one(
        pg.insert(Account)
        .values(Account(email="ada@example.com", full_name="Ada"))
        .returning(Account)
    )
    await pg_db.execute(
        pg.insert(Order).values(
            Order(
                account_id=acc.account_id,
                order_status_id=OrderStatus.OPEN,
                amount=Decimal("50.00"),
            )
        )
    )

    # Evolve v1 -> v2 online!
    v2_tables = (OrderStatusTypeV2, AccountV2, OrderV2, AuditLog, RoomBooking)
    plan_v2 = await pgm.plan_migration(pg_db, v2_tables, name="v2_online", version="0002_v2_online")
    assert not plan_v2.has_destructive
    assert not plan_v2.has_breaking

    v2_sqls = [normalize_sql_for_docs(s.sql) for s in plan_v2.steps if s.sql]
    assert v2_sqls == pg_snapshot(name="v2_online_sql")

    uniq_idx = [s for s in plan_v2.steps if s.sql and "CREATE UNIQUE INDEX CONCURRENTLY" in s.sql]
    uniq_attach = [s for s in plan_v2.steps if s.sql and "UNIQUE USING INDEX" in s.sql]
    assert len(uniq_idx) == 1 and not uniq_idx[0].transactional
    assert len(uniq_attach) == 1 and uniq_attach[0].transactional

    chk_add = [
        i
        for i, s in enumerate(plan_v2.steps)
        if s.sql and "CHECK (" in s.sql and "NOT VALID" in s.sql
    ]
    chk_val = [
        i
        for i, s in enumerate(plan_v2.steps)
        if s.sql and "VALIDATE CONSTRAINT" in s.sql and "chk_order_amount_nonneg" in s.sql
    ]
    assert len(chk_add) == 1 and len(chk_val) == 1
    assert chk_val[0] > chk_add[0]
    assert plan_v2.steps[chk_val[0]].separate_tx is True

    rec2 = await pgm.sync_schema(pg_db, v2_tables, name="v2_online", version="0002_v2_online")
    assert rec2 is not None
    assert rec2.parent_version == "0001_initial"
    assert (await pgm.plan_migration(pg_db, v2_tables)).ops == ()
    assert (await pgm.check_drift(pg_db, tables=v2_tables)).in_sync

    statuses = await pg_db.all(
        pg.select(OrderStatusTypeV2).order_by(OrderStatusTypeV2.order_status_type_id.asc())
    )
    assert [s.code for s in statuses] == ["draft", "open", "shipped"]

    acc_v2 = await pg_db.one(pg.select(AccountV2).where(AccountV2.account_id == acc.account_id))
    assert acc_v2.updated_at is not None
    assert acc_v2.nickname is None

    stmt = pg.select(OrderV2).join(AccountV2).order_by(OrderV2.customer_order_id.asc())
    async with pg_db.trace() as tr:
        await pg_db.all(stmt)
    plan_explain = await pg_db.explain(stmt, disable_seqscan=True)
    readme, svg = render_scenario_readme(
        title="PostgreSQL 18+ Self-Hosted `_pgdorm` Migrations",
        overview=(
            "Pure-Python, functional data-oriented migration engine self-hosted in `_pgdorm` "
            "using top-level `pg.Table`/`pg.TypeTable` models, read-only `pg_catalog` ORM models, "
            "1-RTT PG 18 catalog introspection, 3-way drift detection, PG 18 online "
            "`NOT NULL NOT VALID` / `CONCURRENTLY` DDL, and a zero-dependency stdlib CLI."
        ),
        tables=[OrderStatusTypeV2, AccountV2, OrderV2, AuditLog, RoomBooking],
        records=[
            SpecRecord(
                test_name="v2 Joined Query After Online Migration",
                sql=pg_db.compile(stmt).sql,
                rtts=tr.rtts,
                plan_summary=plan_explain.summary(),
            )
        ],
        test_file="test_migrations.py",
    )
    write_or_check_readme(
        Path(__file__).with_name("README.md"),
        readme,
        svg_content=svg,
        update=bool(request.config.getoption("--update-readmes")),
        check=bool(request.config.getoption("--check-readmes")),
    )


# ---------------------------------------------------------------------------
# Read-only `pg_catalog` ORM models (System tables as first-class pg.Table)
# ---------------------------------------------------------------------------


async def test_readonly_pg_catalog_system_tables_as_orm_models(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (OrderStatusType, Account, Order), version="0001")

    # Query `pg_catalog.pg_namespace` directly via ReadPool -> hydrated slotted PgNamespace!
    ro = pg_db.read_only()
    ns = await ro.one(pg.select(pgm.PgNamespace).where(pgm.PgNamespace.nspname == pg_db.schema))
    assert isinstance(ns, pgm.PgNamespace)
    assert ns.nspname == pg_db.schema
    assert ns.oid > 0

    # ORM JOIN across `pg_class` -> `pg_namespace` (using declared FK, zero raw SQL!).
    rel_rows = await ro.all(
        pg.select(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where((pgm.PgNamespace.nspname == pg_db.schema) & (pgm.PgClass.relkind == "r"))
        .order_by(pgm.PgClass.relname.asc())
    )
    assert [r.relname for r in rel_rows] == ["account", "customer_order", "order_status_type"]

    # Query PG 18 `pg_constraint` (`contype = 'n'` NOT NULL) & `pg_index` directly!
    nn_rows = await ro.all(
        pg.select(pgm.PgConstraint)
        .join(pgm.PgClass)
        .where(
            (pgm.PgClass.relnamespace == ns.oid)
            & (pgm.PgClass.relname == "account")
            & (pgm.PgConstraint.contype == "n")
        )
    )
    assert len(nn_rows) >= 4
    assert all(c.convalidated for c in nn_rows)

    # `read_only=True` tables reject both DML mutations AND DDL generation loudly!
    with pytest.raises(pg.UnsafeDmlError):
        pg.insert(pgm.PgClass)
    with pytest.raises(pg.UnsafeDmlError):
        pg.update(pgm.PgNamespace)
    with pytest.raises(pg.UnsafeDmlError):
        pg.delete(pgm.PgConstraint)
    with pytest.raises(pg.SchemaLintError):
        await pg_db.create_all(pgm.PgNamespace)

    # Passing read_only=True tables to snapshot_from_tables safely ignores them.
    snap = pgm.snapshot_from_tables(Account, pgm.PgClass, pgm.PgNamespace, schema=pg_db.schema)
    assert list(snap.tables) == ["account"]


# ---------------------------------------------------------------------------
# Scenarios 3 & 4: PG 18 Online NOT NULL (contype='n') + separate-tx boundary
# ---------------------------------------------------------------------------


async def test_pg18_online_not_null_and_separate_tx_boundary(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    class V1:
        class Profile(pg.Table):
            profile_id: pg.Col[int] = pg.pk(default=pg.identity())
            bio: pg.Col[str | None] = pg.col(default=None)

    class V2:
        class Profile(pg.Table):
            profile_id: pg.Col[int] = pg.pk(default=pg.identity())
            bio: pg.Col[str]

    ProfileV1 = V1.Profile
    ProfileV2 = V2.Profile

    await pgm.sync_schema(pg_db, (ProfileV1,), version="0001")
    await pg_db.execute(pg.insert(ProfileV1).values(ProfileV1(bio="hello")))

    plan = await pgm.plan_migration(pg_db, (ProfileV2,), version="0002", name="bio_not_null")
    assert len(plan.steps) == 2
    assert "ADD CONSTRAINT" in (plan.steps[0].sql or "")
    assert "NOT NULL" in (plan.steps[0].sql or "")
    assert "NOT VALID" in (plan.steps[0].sql or "")
    assert plan.steps[0].lock_mode is pgm.LockMode.ACCESS_EXCLUSIVE
    assert "VALIDATE CONSTRAINT" in (plan.steps[1].sql or "")
    assert plan.steps[1].separate_tx is True
    assert plan.steps[1].lock_mode is pgm.LockMode.SHARE_UPDATE_EXCLUSIVE
    assert [normalize_sql_for_docs(s.sql or "") for s in plan.steps] == pg_snapshot(
        name="pg18_online_not_null"
    )

    await pgm.sync_schema(pg_db, (ProfileV2,), version="0002", name="bio_not_null")

    # Verify PG 18 catalog via our read-only `PgConstraint` ORM model!
    ns = await pg_db.one(pg.select(pgm.PgNamespace).where(pgm.PgNamespace.nspname == pg_db.schema))
    nn = await pg_db.one(
        pg.select(pgm.PgConstraint)
        .join(pgm.PgClass)
        .where(
            (pgm.PgClass.relnamespace == ns.oid)
            & (pgm.PgClass.relname == "profile")
            & (pgm.PgConstraint.contype == "n")
            & (pgm.PgConstraint.conname == "profile_bio_not_null")
        )
    )
    assert nn.convalidated is True
    assert (await pgm.plan_migration(pg_db, (ProfileV2,))).ops == ()


# ---------------------------------------------------------------------------
# Scenarios 5 & 6: Invalid CONCURRENTLY index & unvalidated constraint recovery
# ---------------------------------------------------------------------------


async def test_invalid_concurrent_index_and_unvalidated_constraint_recovery(
    pg_db: TestDB,
) -> None:
    class Tag(pg.Table):
        tag_id: pg.Col[int] = pg.pk(default=pg.identity())
        slug: pg.Col[str]
        label: pg.Col[str | None] = pg.col(default=None)

    await pgm.sync_schema(pg_db, (Tag,), version="0001")
    await pg_db.execute(
        pg.insert_many(Tag, [Tag(slug="dup", label="a"), Tag(slug="dup", label="b")])
    )
    with pytest.raises(pg.UniqueViolationError):
        await pgm.apply_ddl(
            pg_db,
            pgm.create_index(Tag, Tag.slug, name="idx_tag_slug_broken", unique=True),
            online=True,
        )

    nn_not_valid_plan = pgm.compile_plan(
        [pgm.set_not_null(Tag.label, constraint_name="tag_label_not_null")],
        schema=pg_db.schema,
        online=True,
    )
    await pgm.execute_step(pg_db, nn_not_valid_plan.steps[0])

    report = await pgm.check_drift(pg_db, tables=(Tag,))
    assert not report.in_sync
    assert ("tag", "idx_tag_slug_broken") in report.invalid_indexes
    assert ("tag", "tag_label_not_null") in report.unvalidated_constraints

    await pg_db.execute(pg.delete(Tag).where(Tag.tag_id == 2))

    class V2:
        class Tag(pg.Table):
            tag_id: pg.Col[int] = pg.pk(default=pg.identity())
            slug: pg.Col[str]
            label: pg.Col[str]

    TagV2 = V2.Tag

    plan = await pgm.plan_migration(pg_db, (TagV2,), version="0002", name="recover")
    op_kinds = [op.op_kind for op in plan.ops]
    assert "drop_index" in op_kinds
    assert "validate_constraint" in op_kinds

    await pgm.sync_schema(pg_db, (TagV2,), version="0002", name="recover", allow_drift=True)
    final_drift = await pgm.check_drift(pg_db, tables=(TagV2,))
    assert final_drift.in_sync
    assert final_drift.invalid_indexes == ()
    assert final_drift.unvalidated_constraints == ()


# ---------------------------------------------------------------------------
# Scenarios 7, 8 & 9: Volatile defaults, STORED vs VIRTUAL, type widenings, guards
# ---------------------------------------------------------------------------


async def test_hazards_volatile_defaults_stored_generated_widenings_and_guards(
    pg_db: TestDB,
) -> None:
    class V1:
        class Item(pg.Table):
            item_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[Annotated[str, pg.MaxLen(length=16)]]
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=8, scale=2)]]
            qty: pg.Col[pg.Int4]
            rank: pg.Col[pg.Int4] = pg.col(default=0)
            legacy: pg.Col[str | None] = pg.col(default=None)

    ItemV1 = V1.Item
    await pgm.sync_schema(pg_db, (ItemV1,), version="0001")

    class VVol:
        class Item(pg.Table):
            item_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[Annotated[str, pg.MaxLen(length=16)]]
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=8, scale=2)]]
            qty: pg.Col[pg.Int4]
            rank: pg.Col[pg.Int4] = pg.col(default=0)
            legacy: pg.Col[str | None] = pg.col(default=None)
            tok: pg.Col[UUID] = pg.col(default=pg.uuidv7())
            stored_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = (
                pg.generated("price * qty", mode="stored")
            )
            virt_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = (
                pg.generated("price * qty", mode="virtual")
            )

    ItemVolatile = VVol.Item
    p_vol = await pgm.plan_migration(pg_db, (ItemVolatile,))
    hazard_codes = {h.code for h in p_vol.hazards}
    assert "volatile_column_default_rewrite" in hazard_codes
    assert "stored_generated_column_rewrite" in hazard_codes
    with pytest.raises(pgm.UnsafeMigrationError):
        await pgm.sync_schema(pg_db, (ItemVolatile,))

    class VWide:
        class Item(pg.Table):
            item_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[str]
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]]
            qty: pg.Col[pg.Int4]
            rank: pg.Col[pg.Int4] = pg.col(default=0)
            legacy: pg.Col[str | None] = pg.col(default=None)
            virt_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = (
                pg.generated("price * qty", mode="virtual")
            )

    ItemWidened = VWide.Item
    p_wide = await pgm.plan_migration(pg_db, (ItemWidened,), version="0002", name="safe_widen")
    assert not p_wide.has_destructive
    assert not p_wide.has_breaking
    await pgm.sync_schema(pg_db, (ItemWidened,), version="0002", name="safe_widen")
    assert (await pgm.plan_migration(pg_db, (ItemWidened,))).ops == ()

    class VDest:
        class Item(pg.Table):
            item_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[str]
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]]
            qty: pg.Col[pg.Int4]
            rank: pg.Col[int] = pg.col(default=0)
            virt_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = (
                pg.generated("price * qty", mode="virtual")
            )

    ItemDestructive = VDest.Item

    with pytest.raises(pgm.UnsafeMigrationError) as exc_info:
        await pgm.sync_schema(pg_db, (ItemDestructive,), version="0003")
    codes = {h.code for h in exc_info.value.hazards}
    assert "drop_column" in codes
    assert "alter_column_type_rewrite" in codes

    await pgm.sync_schema(pg_db, (ItemDestructive,), version="0003", allow_destructive=True)
    assert (await pgm.plan_migration(pg_db, (ItemDestructive,))).ops == ()

    with pytest.raises(pgm.UnsafeMigrationError):
        await pgm.sync_schema(pg_db, (), version="0004")
    await pgm.sync_schema(pg_db, (), version="0004", allow_destructive=True)
    assert (await pgm.introspect_schema(pg_db, pg_db.schema)).tables == {}


# ---------------------------------------------------------------------------
# Scenarios 10, 11, 12 & 13: Circular FKs, self-FKs, quoted/>63B idents, chained ops, partitions
# ---------------------------------------------------------------------------


async def test_circular_fks_self_fks_long_idents_and_partitioned_tables(pg_db: TestDB) -> None:
    class _ReservedScope:
        class Order(pg.Table):
            order_id: pg.Col[int] = pg.pk(default=pg.identity())
            from_src: pg.Col[str] = pg.col(default="web")
            CamelCase: pg.Col[str | None] = pg.col(default=None)

    ReservedOrder = _ReservedScope.Order

    class Employee(pg.Table):
        employee_id: pg.Col[int] = pg.pk(default=pg.identity())
        manager_id: pg.Col[int | None] = pg.col(default=None)

    class VeryLongEnterpriseOrderFulfillmentAuditRecord(pg.Table):
        very_long_enterprise_order_fulfillment_audit_record_id: pg.Col[int] = pg.pk(
            default=pg.identity()
        )
        order_id: pg.Col[int] = pg.fk(ReservedOrder.order_id, on_delete="cascade")

    VeryLongChildTable = VeryLongEnterpriseOrderFulfillmentAuditRecord

    class MetricEvent(
        pg.Table,
        partition_by=pg.PartitionBy(strategy="range", columns=("occurred_on",)),
    ):
        metric_event_id: pg.Col[int] = pg.pk(default=pg.identity())
        occurred_on: pg.Col[datetime] = pg.pk()
        value: pg.Col[int]

    all_tbls = (ReservedOrder, Employee, VeryLongChildTable, MetricEvent)
    desired = pgm.snapshot_from_tables(*all_tbls, schema=pg_db.schema)
    for tsnap in desired.tables.values():
        for idx in tsnap.indexes:
            assert len(idx.name.encode("utf-8")) <= 63
    await pgm.sync_schema(pg_db, all_tbls, version="0001", name="edge_cases")
    assert (await pgm.plan_migration(pg_db, all_tbls)).ops == ()

    team_snap = pgm.TableSnapshot(
        name="team",
        columns=(
            pgm.ColumnSnapshot(name="team_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="lead_member_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="team_lead_member_id_fkey",
                columns=("lead_member_id",),
                ref_schema=pg_db.schema,
                ref_table="member",
                ref_columns=("member_id",),
            ),
        ),
    )
    member_snap = pgm.TableSnapshot(
        name="member",
        columns=(
            pgm.ColumnSnapshot(name="member_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="team_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="member_team_id_fkey",
                columns=("team_id",),
                ref_schema=pg_db.schema,
                ref_table="team",
                ref_columns=("team_id",),
            ),
        ),
    )
    emp_self_fk = pgm.FkSnapshot(
        name="employee_manager_id_fkey",
        columns=("manager_id",),
        ref_schema=pg_db.schema,
        ref_table="employee",
        ref_columns=("employee_id",),
    )
    cyc_ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema=pg_db.schema, tables={}),
        pgm.SchemaSnapshot(schema=pg_db.schema, tables={"team": team_snap, "member": member_snap}),
    )

    m0002 = pgm.Migration(
        version="0002",
        name="circular_and_part_idx",
        ops=(
            *cyc_ops,
            pgm.AddForeignKey(table="employee", fk=emp_self_fk),
            pgm.create_index(MetricEvent, MetricEvent.value),
        ),
    )
    applied = await pgm.upgrade_schema(pg_db, [m0002])
    assert len(applied) == 1
    steps = await pgm.migration_steps(pg_db, migration_id=applied[0].migration_id)
    part_idx_steps = [s for s in steps if s.op_kind == "create_index"]
    assert len(part_idx_steps) == 1
    assert part_idx_steps[0].transactional is True
    assert "CONCURRENTLY" not in (part_idx_steps[0].sql_text or "")


async def test_chained_ops_new_table_index_and_rename_chain(pg_db: TestDB) -> None:
    new_snap = pgm.TableSnapshot(
        name="widget",
        columns=(
            pgm.ColumnSnapshot(name="widget_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="old_title", pg_type="text"),
        ),
    )
    m0001 = pgm.Migration(
        version="0001",
        name="chained",
        ops=(
            pgm.CreateTable(table=new_snap),
            pgm.create_index("widget", "old_title", name="idx_widget_title"),
            pgm.rename_table(old="widget", new="gadget"),
            pgm.rename_column("gadget", old="old_title", new="title"),
            pgm.create_index("gadget", "title", name="idx_gadget_title"),
        ),
    )
    applied = await pgm.upgrade_schema(pg_db, [m0001], allow_breaking=True)
    steps = await pgm.migration_steps(pg_db, migration_id=applied[0].migration_id)
    assert all("CONCURRENTLY" not in (s.sql_text or "") for s in steps)
    snap = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert "gadget" in snap.tables
    assert "title" in snap.tables["gadget"].column_map()


# ---------------------------------------------------------------------------
# Scenarios 14, 15, 16 & 17: Drift, lock_timeout 55P03 + retry, lease lock, partial failure
# ---------------------------------------------------------------------------


async def test_three_way_drift_detection(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (Account,), version="0001")
    assert (await pgm.check_drift(pg_db, tables=(Account,))).in_sync

    await pgm.apply_ddl(
        pg_db,
        pgm.AddColumn(
            table="account",
            column=pgm.ColumnSnapshot(name="rogue", pg_type="text", nullable=True),
        ),
    )
    report = await pgm.check_drift(pg_db, tables=(Account,))
    assert not report.in_sync
    assert any(item.table == "account" and item.kind == "add_column" for item in report.items)

    with pytest.raises(pgm.DriftError):
        await pgm.sync_schema(pg_db, (Account,), version="0002")

    await pgm.sync_schema(
        pg_db, (Account,), version="0002", allow_drift=True, allow_destructive=True
    )
    assert (await pgm.check_drift(pg_db, tables=(Account,))).in_sync


async def test_lock_timeout_fast_fail_and_retry_recovery(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pgm.sync_schema(pg_db, (Account,), version="0001")

    class _VAdd:
        class Account(pg.Table):
            account_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
            full_name: pg.Col[str] = pg.col()
            active: pg.Col[bool] = pg.col(default=True)
            created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
            bio: pg.Col[str | None] = pg.col(default=None)

    AccountAdd = _VAdd.Account

    blocker_pool = await pg.Pool.connect(
        pg_info.dsn, max_size=2, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.all(pg.select(Account))
            with pytest.raises(pgm.MigrationLockError):
                await pgm.sync_schema(
                    pg_db,
                    (AccountAdd,),
                    version="0002_blocked",
                    lock_timeout="100ms",
                    lock_retries=1,
                )

        gate = asyncio.Event()
        release = asyncio.Event()

        async def _brief_blocker() -> None:
            async with blocker_pool.transaction() as btx:
                await btx.all(pg.select(Account))
                gate.set()
                await release.wait()

        task = asyncio.create_task(_brief_blocker())
        await gate.wait()

        async def _release_soon() -> None:
            await asyncio.sleep(0.25)
            release.set()

        rel_task = asyncio.create_task(_release_soon())
        rec = await pgm.sync_schema(
            pg_db,
            (AccountAdd,),
            version="0002_retried",
            lock_timeout="50ms",
            lock_retries=5,
            lock_retry_delay=0.08,
        )
        await asyncio.gather(task, rel_task)
        assert rec is not None and rec.migration_status_id is pgm.MigrationStatusEnum.APPLIED
    finally:
        await blocker_pool.close()


async def test_pgbouncer_safe_lease_lock_and_expired_lease_reclaim(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (Account,), version="0001")

    # Insert an active RUNNING row directly via our typed `MigrationRecord` ORM model!
    await pg_db.execute(
        pg.insert(pgm.MigrationRecord).values(
            pgm.MigrationRecord(
                target_schema=pg_db.schema,
                version="0002_lock",
                name="active",
                migration_mode_id=pgm.MigrationModeEnum.SYNC,
                migration_status_id=pgm.MigrationStatusEnum.RUNNING,
                checksum="abc",
                ops_json=[],
                schema_snapshot={},
                locked_by="other:999",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    class _VNext:
        class Account(pg.Table):
            account_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
            full_name: pg.Col[str] = pg.col()
            active: pg.Col[bool] = pg.col(default=True)
            created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
            extra: pg.Col[str | None] = pg.col(default=None)

    AccountNext = _VNext.Account

    with pytest.raises(pgm.MigrationLockError):
        await pgm.sync_schema(pg_db, (AccountNext,), version="0002_contend")

    # Expire the lease via typed ORM update -> sync_schema reclaims it cleanly!
    await pg_db.execute(
        pg.update(pgm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pgm.MigrationRecord.target_schema == pg_db.schema)
            & (pgm.MigrationRecord.version == "0002_lock")
        )
    )
    rec = await pgm.sync_schema(pg_db, (AccountNext,), version="0002_reclaimed")
    assert rec is not None and rec.migration_status_id is pgm.MigrationStatusEnum.APPLIED


async def test_partial_failure_step_audit_and_clean_retry(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (Account,), version="0001")
    await pg_db.execute(
        pg.insert_many(
            Account,
            [
                Account(email="dup1@example.com", full_name="Dup"),
                Account(email="dup2@example.com", full_name="Dup"),
            ],
        )
    )

    m_fail = pgm.Migration(
        version="0002",
        name="partial_fail",
        ops=(
            pgm.AddColumn(
                table="account",
                column=pgm.ColumnSnapshot(name="good_col", pg_type="text", nullable=True),
            ),
            pgm.create_index(Account, Account.full_name, name="idx_dup_fail", unique=True),
        ),
    )

    with pytest.raises(pg.PostgresError):
        await pgm.upgrade_schema(pg_db, [m_fail])

    hist = await pgm.migration_history(pg_db)
    failed = hist[-1]
    assert failed.migration_status_id is pgm.MigrationStatusEnum.FAILED
    assert failed.error_detail is not None
    steps = await pgm.migration_steps(pg_db, migration_id=failed.migration_id)
    assert len(steps) == 2
    assert steps[0].migration_status_id is pgm.MigrationStatusEnum.APPLIED
    assert steps[1].migration_status_id is pgm.MigrationStatusEnum.FAILED
    events = await pgm.migration_events(pg_db, migration_id=failed.migration_id)
    assert any(e.migration_event_type_id is pgm.MigrationEventTypeEnum.STEP_FAIL for e in events)

    m_fixed = pgm.Migration(
        version="0002",
        name="partial_fail",
        ops=(pgm.analyze_table(Account),),
    )
    applied = await pgm.upgrade_schema(pg_db, [m_fixed])
    assert len(applied) == 1 and applied[0].migration_status_id is pgm.MigrationStatusEnum.APPLIED


# ---------------------------------------------------------------------------
# Scenarios 18 & 19: Mode B pgm.Migration, RenameColumn, RunPython, checksum, baseline
# ---------------------------------------------------------------------------


async def test_versioned_migration_rename_run_python_checksum_and_render(pg_db: TestDB) -> None:
    plan1 = await pgm.plan_migration(pg_db, (Account,), version="0001", name="init_accounts")

    # Verify render_python_migration() emits valid executable Python Migration value!
    rendered_src = pgm.render_python_migration(plan1, var_name="M0001_INIT")
    ns: dict[str, Any] = {}
    exec(rendered_src, ns)
    m0001 = ns["M0001_INIT"]
    assert isinstance(m0001, pgm.Migration)

    class _VRenamed:
        class Account(pg.Table):
            account_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[str] = pg.col(unique=True)
            display_name: pg.Col[str] = pg.col()

    AccountRenamed = _VRenamed.Account

    async def _backfill_display(tx: pg.Transaction) -> None:
        await tx.execute(
            pg.update(AccountRenamed)
            .set(display_name=pg.func("upper", AccountRenamed.display_name))
            .allow_full_table(reason="uppercase display_name during migration")
        )

    m0002 = pgm.Migration(
        version="0002",
        name="rename_and_backfill",
        ops=(
            pgm.rename_column(Account, old="full_name", new="display_name"),
            pgm.RunPython(name="upper_display", fn=_backfill_display),
        ),
    )

    applied1 = await pgm.upgrade_schema(pg_db, [m0001])
    assert len(applied1) == 1
    await pg_db.execute(
        pg.insert(Account).values(Account(email="grace@example.com", full_name="Grace"))
    )

    applied2 = await pgm.upgrade_schema(pg_db, [m0001, m0002], allow_breaking=True)
    assert len(applied2) == 1 and applied2[0].version == "0002"

    rows = await pg_db.all(pg.select(AccountRenamed).columns(AccountRenamed.display_name))
    assert rows == [("GRACE",)]

    m0002_tampered = pgm.Migration(
        version="0002",
        name="rename_and_backfill",
        ops=(pgm.rename_column(Account, old="full_name", new="other_name"),),
    )
    with pytest.raises(pgm.ChecksumMismatchError):
        await pgm.upgrade_schema(pg_db, [m0001, m0002_tampered], allow_breaking=True)

    with pytest.raises(pgm.HistoryDivergenceError):
        await pgm.upgrade_schema(pg_db, [m0001])


async def test_baseline_adoption_and_pre_baseline_skip(pg_db: TestDB) -> None:
    await pg_db.create_all(OrderStatusType, Account, Order)
    base = await pgm.baseline_schema(
        pg_db,
        (OrderStatusType, Account, Order),
        version="0002_baseline",
        name="existing_prod",
    )
    assert base.migration_mode_id is pgm.MigrationModeEnum.BASELINE
    assert (await pgm.check_drift(pg_db, tables=(OrderStatusType, Account, Order))).in_sync
    assert (await pgm.plan_migration(pg_db, (OrderStatusType, Account, Order))).ops == ()

    async def _must_not_run(_tx: pg.Transaction) -> None:
        raise AssertionError("pre-baseline migration must be skipped")

    m_old = pgm.Migration(
        version="0001",
        name="pre_baseline_ignored",
        ops=(pgm.RunPython(name="must_be_skipped", fn=_must_not_run),),
    )
    m_next = pgm.Migration(
        version="0003",
        name="post_baseline_col",
        ops=(
            pgm.AddColumn(
                table="account",
                column=pgm.ColumnSnapshot(name="locale", pg_type="text", nullable=True),
            ),
        ),
    )
    applied = await pgm.upgrade_schema(pg_db, [m_old, m_next])
    assert [r.version for r in applied] == ["0003"]
    assert (
        "locale"
        in (await pgm.introspect_schema(pg_db, pg_db.schema)).tables["account"].column_map()
    )


# ---------------------------------------------------------------------------
# Bonus Scenario 21: Migration functions statically reject ReadPool in `ty`
# ---------------------------------------------------------------------------


def test_migration_functions_reject_read_pool_statically_in_ty(tmp_path: Path) -> None:
    bad = tmp_path / "bad_migrator.py"
    bad.write_text(
        "\n".join(
            [
                "import pgdorm as pg",
                "import pgdorm.migrate as pgm",
                "from tests.migrations.schema import Account",
                "",
                "async def bad(ro: pg.ReadPool) -> None:",
                "    await pgm.sync_schema(ro, (Account,))",
                "    await pgm.upgrade_schema(ro, ())",
            ]
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ty",
            "check",
            "--extra-search-path",
            str(_REPO_ROOT / "python"),
            "--extra-search-path",
            str(_REPO_ROOT),
            str(bad),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "invalid-argument-type" in (proc.stdout + proc.stderr)


# ---------------------------------------------------------------------------
# Wave 1 User Flows: Cross-schema FKs, full op lifecycle, render round-trip, ledger
# ---------------------------------------------------------------------------


async def test_cross_schema_fk_and_on_delete_action_introspection(pg_db: TestDB) -> None:
    ref_schema = f"{pg_db.schema}_ref"
    await pgm.apply_ddl(pg_db, pgm.create_schema(ref_schema, if_not_exists=True))
    try:

        class RefTenant(pg.Table, schema=ref_schema):
            ref_tenant_id: pg.Col[int] = pg.pk(default=pg.identity())
            slug: pg.Col[str] = pg.col(unique=True)

        class TeamMember(pg.Table):
            team_member_id: pg.Col[int] = pg.pk(default=pg.identity())
            ref_tenant_id: pg.Col[int] = pg.fk(RefTenant.ref_tenant_id, on_delete="restrict")
            member_code: pg.Col[int] = pg.col()
            __constraints__ = (pg.Unique(ref_tenant_id, member_code, name="uq_member_tenant_code"),)

        class FallbackOwner(pg.Table):
            fallback_owner_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()

        class Ticket(pg.Table):
            ticket_id: pg.Col[int] = pg.pk(default=pg.identity())
            ref_tenant_id: pg.Col[int] = pg.fk(RefTenant.ref_tenant_id, on_delete="cascade")
            assignee_code: pg.Col[int | None] = pg.col(default=None)
            fallback_owner_id: pg.Col[int] = pg.col(default=1)
            __constraints__ = (
                pg.ForeignKey(
                    local_refs=(ref_tenant_id, assignee_code),
                    ref_cols=(TeamMember.ref_tenant_id, TeamMember.member_code),
                    on_delete=pg.SetNull(assignee_code),
                    name="fk_ticket_assignee",
                ),
            )

        await pg_db.create_all(RefTenant, TeamMember, FallbackOwner, Ticket)

        # Triggers Wave 3 cross-schema FK resolution + SET NULL (col) decoding
        live = await pgm.introspect_schema(pg_db, pg_db.schema)
        desired = pgm.snapshot_from_tables(TeamMember, FallbackOwner, Ticket, schema=pg_db.schema)
        assert pgm.diff_snapshots(live, desired) == ()

        # Also add an ON DELETE SET DEFAULT FK via typed AddForeignKey and verify introspection
        await pgm.apply_ddl(
            pg_db,
            pgm.AddForeignKey(
                table="ticket",
                fk=pgm.FkSnapshot(
                    name="fk_ticket_fallback_default",
                    columns=("fallback_owner_id",),
                    ref_schema=pg_db.schema,
                    ref_table="fallback_owner",
                    ref_columns=("fallback_owner_id",),
                    on_delete="SET DEFAULT",
                ),
            ),
        )
        live_with_default = await pgm.introspect_schema(pg_db, pg_db.schema)
        fks = {fk.name: fk for fk in live_with_default.tables["ticket"].foreign_keys}
        assert fks["fk_ticket_assignee"].on_delete == 'SET NULL ("assignee_code")'
        assert any(
            fk.ref_schema == ref_schema and fk.ref_table == "ref_tenant" for fk in fks.values()
        )
        assert fks["fk_ticket_fallback_default"].on_delete == "SET DEFAULT"
    finally:
        await pgm.apply_ddl(pg_db, pgm.drop_schema(ref_schema, if_exists=True, cascade=True))


async def test_full_schema_evolution_ops_hazards_and_uuid_type_table(pg_db: TestDB) -> None:
    class RegionCode(Enum):
        EU = UUID("00000000-0000-0000-0000-000000000001")
        US = UUID("00000000-0000-0000-0000-000000000002")

    class RegionType(pg.TypeTable, enum=RegionCode):
        region_type_id: pg.Col[RegionCode] = pg.pk()

    class V1:
        class Product(pg.Table):
            product_id: pg.Col[int] = pg.pk(default=pg.identity())
            sku: pg.Col[Annotated[str, pg.MaxLen(length=32)]] = pg.col()
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.col(
                default=Decimal("0.00")
            )
            region_type_id: pg.Col[RegionCode] = pg.fk(
                RegionType.region_type_id, on_delete="restrict"
            )
            legacy_tag: pg.Col[str] = pg.col(default="old")
            created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
            __constraints__ = (
                pg.Unique(sku, name="uq_product_sku"),
                pg.Check(expr_sql="price >= 0", name="chk_product_price"),
                pg.Index(legacy_tag, name="idx_product_legacy"),
            )

    ProductV1 = V1.Product

    # sync_type_table helper validation
    assert pgm.sync_type_table(RegionType).pk_pg_type == "uuid"
    with pytest.raises(ValueError, match=r"not a pg\.TypeTable"):
        pgm.sync_type_table(Account)

    # Initial sync with UUID-PK TypeTable
    await pgm.sync_schema(pg_db, (RegionType, ProductV1), version="0001_init")
    seeded = await pg_db.all(pg.select(RegionType).order_by(RegionType.code.asc()))
    assert [(r.region_type_id, r.code) for r in seeded] == [
        (RegionCode.EU, "eu"),
        (RegionCode.US, "us"),
    ]

    # V2: safe varchar widening, drop default/NOT NULL/unique/check/idx/FK
    class V2:
        class Product(pg.Table):
            product_id: pg.Col[int] = pg.pk(default=pg.identity())
            sku: pg.Col[Annotated[str, pg.MaxLen(length=64)]] = pg.col()
            price: pg.Col[Decimal] = pg.col()
            region_type_id: pg.Col[RegionCode] = pg.col()
            legacy_tag: pg.Col[str | None] = pg.col()
            created_at: pg.Col[datetime] = pg.col()

    ProductV2 = V2.Product

    live_v1 = await pgm.introspect_schema(pg_db, pg_db.schema, type_tables=(RegionType,))
    desired_v2 = pgm.snapshot_from_tables(RegionType, ProductV2, schema=pg_db.schema)
    diff_ops = pgm.diff_snapshots(live_v1, desired_v2)
    op_kinds = {op.op_kind for op in diff_ops}
    assert {
        "alter_column_type",
        "drop_column_default",
        "drop_not_null",
        "drop_constraint",
        "drop_index",
    } <= op_kinds

    # Safe varchar(32)->varchar(64) and numeric(10,2)->numeric emit zero table-rewrite hazards!
    plan_v2 = pgm.compile_plan(
        diff_ops, version="0002_evolve", name="evolve", schema=pg_db.schema, online=True
    )
    assert not any(h.code == "alter_column_type_rewrite" for h in plan_v2.hazards)

    await pgm.sync_schema(
        pg_db,
        (RegionType, ProductV2),
        version="0002_evolve",
        allow_breaking=True,
        allow_destructive=True,
    )

    # Exercise typed op helpers, DropTable(cascade=True), offline DDL, and ident hazard
    class VHelper:
        class Product(pg.Table):
            product_id: pg.Col[int] = pg.pk(default=pg.identity())
            notes: pg.Col[str | None] = pg.col(default=None)

    ProductHelper = VHelper.Product

    m_helpers = pgm.Migration(
        version="0003_helpers",
        name="helpers",
        ops=(
            pgm.add_column(ProductHelper.notes),
            pgm.SetColumnDefault(table="product", column="notes", default_sql="'n/a'"),
            pgm.add_unique(ProductHelper, ProductHelper.notes, name="uq_product_notes"),
            pgm.add_check(ProductHelper, name="chk_notes_len", expr_sql="length(notes) < 200"),
            pgm.drop_not_null(ProductHelper.notes),
            pgm.drop_column(ProductHelper, ProductHelper.notes),
        ),
    )
    await pgm.upgrade_schema(
        pg_db, [m_helpers], online=False, allow_breaking=True, allow_destructive=True
    )

    # Offline DDL & 63-byte identifier hazard checks via pure compile_plan
    long_ident = "x" * 70
    offline_plan = pgm.compile_plan(
        (
            pgm.SetNotNull(table="product", column="legacy_tag", constraint_name=long_ident),
            pgm.AddForeignKey(
                table="product",
                fk=pgm.FkSnapshot(
                    name="fk_prod_region",
                    columns=("region_type_id",),
                    ref_schema=pg_db.schema,
                    ref_table="region_type",
                    ref_columns=("region_type_id",),
                ),
            ),
            pgm.AlterColumnType(
                table="product",
                column="sku",
                old_type="character varying(64)",
                new_type="character varying(64)",
            ),
            pgm.AlterColumnType(
                table="product",
                column="sku",
                old_type=None,
                new_type="text",
            ),
            pgm.DropIndex(table="product", name="idx_offline_gone", partitioned=False),
            pgm.DropTable(table="product", cascade=True),
        ),
        version="0004_offline",
        name="offline",
        schema=pg_db.schema,
        online=False,
    )
    assert any(h.code == "identifier_too_long" for h in offline_plan.hazards)
    assert any("CASCADE" in (s.sql or "") for s in offline_plan.steps)

    # Apply DropTable(cascade=True) live to prove DDL executes cleanly
    await pgm.apply_ddl(pg_db, pgm.DropTable(table="product", cascade=True))
    assert "product" not in (await pgm.introspect_schema(pg_db, pg_db.schema)).tables


def test_render_python_migration_round_trip_for_all_ops() -> None:
    async def backfill_fn(tx: pg.Transaction) -> None:
        await tx.all(pg.select_expr(pg.lit(1)))

    tbl = pgm.TableSnapshot(
        name="item",
        columns=(
            pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
        ),
    )
    all_ops: tuple[pgm.MigrationOp, ...] = (
        pgm.create_schema("aux_schema"),
        pgm.CreateTable(table=tbl, defer_fks=()),
        pgm.AddColumn(
            table="item",
            column=pgm.ColumnSnapshot(name="label", pg_type="text", nullable=True),
        ),
        pgm.SetColumnDefault(table="item", column="label", default_sql="'none'"),
        pgm.DropColumnDefault(table="item", column="label"),
        pgm.SetNotNull(table="item", column="label", constraint_name="item_label_nn"),
        pgm.DropNotNull(table="item", column="label"),
        pgm.AlterColumnType(
            table="item",
            column="label",
            old_type="character varying(32)",
            new_type="text",
            using_sql="label::text",
        ),
        pgm.RenameColumn(table="item", old_name="label", new_name="title"),
        pgm.AddForeignKey(
            table="item",
            fk=pgm.FkSnapshot(
                name="fk_item_parent",
                columns=("item_id",),
                ref_schema="public",
                ref_table="item",
                ref_columns=("item_id",),
            ),
        ),
        pgm.AddCheck(
            table="item",
            check=pgm.CheckSnapshot(name="chk_code", expr_sql="length(code) > 0"),
        ),
        pgm.AddUnique(
            table="item",
            unique=pgm.UniqueSnapshot(name="uq_code", columns=("code",)),
        ),
        pgm.ValidateConstraint(table="item", name="chk_code"),
        pgm.DropConstraint(table="item", name="chk_code"),
        pgm.CreateIndex(
            table="item",
            index=pgm.IndexSnapshot(name="idx_item_title", columns=("title",)),
            partitioned=False,
        ),
        pgm.DropIndex(table="item", name="idx_item_title", partitioned=False),
        pgm.SyncTypeTable(
            table="status",
            pk_column="status_id",
            pk_pg_type="integer",
            seeds=(("1", "open"),),
        ),
        pgm.analyze_table("item"),
        pgm.enable_rls("item", force=True),
        pgm.create_policy("item", name="p_tenant", using_sql="true", with_check_sql="true"),
        pgm.grant_schema("aux_schema", role="app_role", scope="schema_usage"),
        pgm.RunPython(name="backfill_fn", fn=backfill_fn),
        pgm.DropColumn(table="item", column="title"),
        pgm.RenameTable(old_name="item", new_name="archived_item"),
        pgm.DropTable(table="archived_item", cascade=True),
        pgm.drop_schema("aux_schema", if_exists=True, cascade=True),
    )

    plan = pgm.compile_plan(all_ops, version="0099", name="full_catalog", schema="public")
    rendered = pgm.render_python_migration(plan)

    ns: dict[str, Any] = {"pg": pg, "backfill_fn": backfill_fn}
    exec(rendered, ns)
    rehydrated = ns["M_0099_FULL_CATALOG"]
    assert isinstance(rehydrated, pgm.Migration)
    assert rehydrated.ops == all_ops

    plan2 = pgm.compile_plan(
        rehydrated.ops, version=rehydrated.version, name=rehydrated.name, schema="public"
    )
    assert plan2.checksum == plan.checksum
    assert [s.sql for s in plan2.steps] == [s.sql for s in plan.steps]


async def test_ledger_queries_execute_step_and_tx_failure_recording(pg_db: TestDB) -> None:
    # Cold-schema queries before any migrations (incl. missing TypeTable introspection)
    assert await pgm.migration_history(pg_db) == []
    assert await pgm.migration_steps(pg_db) == []
    assert await pgm.migration_events(pg_db) == []
    empty_intro = await pgm.introspect_schema(pg_db, pg_db.schema, type_tables=(OrderStatusType,))
    assert empty_intro.tables == {}

    await pg_db.create_all(Account)
    partial_intro = await pgm.introspect_schema(pg_db, pg_db.schema, type_tables=(OrderStatusType,))
    assert "account" in partial_intro.tables and "order_status" not in partial_intro.tables

    # Runtime ReadPool rejection on write migration function
    ro_any: Any = pg_db.read_only()
    with pytest.raises(TypeError, match="read-write"):
        await pgm.sync_schema(ro_any, (Account,))

    # Invalid empty version rejected upfront
    with pytest.raises(ValueError, match="non-empty `version`"):
        await pgm.upgrade_schema(pg_db, [pgm.Migration(version="", name="bad", ops=())])

    # execute_step handles RunPython actions directly
    ran: list[int] = []

    async def _py_step(tx: pg.Transaction) -> None:
        val = await tx.one(pg.select_expr(pg.lit(7)))
        num = val[0]
        assert isinstance(num, int)
        ran.append(num)

    py_plan = pgm.compile_plan(
        (pgm.RunPython(name="record_seven", fn=_py_step),),
        version="0001_py",
        name="py",
        schema=pg_db.schema,
    )
    await pgm.execute_step(pg_db, py_plan.steps[0])
    assert ran == [7]

    # A failing transactional migration records a FAILED migration + FAILED step + event in _pgdorm
    bad_mig = pgm.Migration(
        version="0002_boom",
        name="boom",
        ops=(pgm.DropColumn(table="nonexistent_table_xyz", column="x"),),
    )
    with pytest.raises(pg.PostgresError):
        await pgm.upgrade_schema(pg_db, [bad_mig], allow_destructive=True)

    hist = await pgm.migration_history(pg_db)
    assert len(hist) == 1
    assert hist[0].migration_status_id is pgm.MigrationStatusEnum.FAILED
    steps = await pgm.migration_steps(pg_db)
    assert any(s.migration_status_id is pgm.MigrationStatusEnum.FAILED for s in steps)
    events = await pgm.migration_events(pg_db)
    assert any(e.migration_event_type_id is pgm.MigrationEventTypeEnum.STEP_FAIL for e in events)


async def test_create_all_qualifies_fks_with_the_referenced_tables_schema(
    pg_db: TestDB,
) -> None:
    other = f"{pg_db.schema}_x"
    await pg_db.create_schema(other)
    try:

        class MigFkOwner(pg.Table):
            mig_fk_owner_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()

        class MigFkPet(pg.Table, schema=other):
            mig_fk_pet_id: pg.Col[int] = pg.pk(default=pg.identity())
            mig_fk_owner_id: pg.Col[int] = pg.fk(MigFkOwner.mig_fk_owner_id)

        Owner = MigFkOwner
        Pet = MigFkPet
        await pg_db.create_all(Owner, Pet)
        owner = await pg_db.one(pg.insert(Owner).values(Owner(label="o")).returning(Owner))
        pet = await pg_db.one(
            pg.insert(Pet).values(Pet(mig_fk_owner_id=owner.mig_fk_owner_id)).returning(Pet)
        )
        assert pet.mig_fk_owner_id == owner.mig_fk_owner_id

        # O9: transactional create_all rolls back earlier tables if a later table fails DDL
        class MigAtomicGood(pg.Table):
            mig_atomic_good_id: pg.Col[int] = pg.pk(default=pg.identity())

        class MigAtomicBad(pg.Table):
            mig_atomic_bad_id: pg.Col[int] = pg.pk(default=pg.identity())
            __constraints__ = (pg.Check(expr_sql="nonexistent_col > 0", name="chk_bad_col"),)

        with pytest.raises(pg.PostgresError):
            await pg_db.create_all(MigAtomicGood, MigAtomicBad)
        live = await pgm.introspect_schema(pg_db, pg_db.schema)
        assert "mig_atomic_good" not in live.tables
    finally:
        await pg_db.drop_schema(other, cascade=True)


async def test_live_schema_evolution_convergence_sti_generated_and_cross_table_fk(
    pg_db: TestDB,
) -> None:
    class ShapeKind(IntEnum):
        CIRCLE = 1
        SQUARE = 2

    class EvShapeKindType(pg.TypeTable, enum=ShapeKind):
        ev_shape_kind_type_id: pg.Col[ShapeKind] = pg.pk()

    class V1:
        class EvFig(pg.Table):
            ev_fig_id: pg.Col[int] = pg.pk(default=pg.identity())
            ev_shape_kind_id: pg.Col[ShapeKind] = pg.discriminator(
                EvShapeKindType.ev_shape_kind_type_id
            )
            net: pg.Col[int] = pg.col()
            gross: pg.Col[int] = pg.generated("net * 2", mode="stored")
            __constraints__ = (pg.Check(expr_sql="net > 0", name="chk_ev_fig_net"),)

        class Circle(EvFig, variant=ShapeKind.CIRCLE):
            radius: pg.Col[int] = pg.col()

        class EvCountry(pg.Table):
            ev_country_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()

    assert V1.Circle is not None
    await pgm.sync_schema(pg_db, (EvShapeKindType, V1.EvFig, V1.EvCountry), online=False)

    # Evolve V1 -> V2: widen STI variants + change CHECK + alter generated expr + add UNIQUE+FK
    class V2:
        class EvFig(pg.Table):
            ev_fig_id: pg.Col[int] = pg.pk(default=pg.identity())
            ev_shape_kind_id: pg.Col[ShapeKind] = pg.discriminator(
                EvShapeKindType.ev_shape_kind_type_id
            )
            net: pg.Col[int] = pg.col()
            gross: pg.Col[int] = pg.generated("net * 3", mode="stored")
            __constraints__ = (pg.Check(expr_sql="net > 5", name="chk_ev_fig_net"),)

        class Circle(EvFig, variant=ShapeKind.CIRCLE):
            radius: pg.Col[int] = pg.col()

        class Square(EvFig, variant=ShapeKind.SQUARE):
            side: pg.Col[int] = pg.col()

        class EvCountry(pg.Table):
            ev_country_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()
            iso: pg.Col[str] = pg.col(unique=True)

    class EvCity(pg.Table):
        ev_city_id: pg.Col[int] = pg.pk(default=pg.identity())
        country_iso: pg.Col[str] = pg.fk(V2.EvCountry.iso)

    assert V2.Circle is not None
    await pgm.sync_schema(
        pg_db,
        (EvShapeKindType, V2.EvFig, V2.EvCountry, EvCity),
        online=False,
        allow_breaking=True,
    )

    # Verify newly widened STI variant inserts cleanly and generated column computes `net * 3`!
    sq = await pg_db.one(
        pg.insert(V2.Square).values(V2.Square(net=10, side=4)).returning(V2.Square)
    )
    assert sq.gross == 30 and sq.side == 4

    # Convergence invariant: planning again on live PG 18 yields ZERO ops (PG canonicalization)!
    plan_after = await pgm.plan_migration(pg_db, (EvShapeKindType, V2.EvFig, V2.EvCountry, EvCity))
    assert plan_after.ops == (), plan_after.ops
    assert (
        await pgm.check_drift(pg_db, tables=(EvShapeKindType, V2.EvFig, V2.EvCountry, EvCity))
    ).in_sync

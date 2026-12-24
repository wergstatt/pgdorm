"""Live PostgreSQL 18/19 tests for comment introspection, SetComment migrations, and drift."""

from dataclasses import replace

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate._catalog import introspect_schemas
from pgdorm.migrate._plan import SetComment
from pgdorm.testing import SqlCoverageConfig, SqlCoverageRecorder, TestDB
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    LoyaltyTierType,
    Region,
    SpeciesType,
)

pytestmark = pytest.mark.integration


async def test_comment_migration_roundtrip_idempotency_and_sql_coverage(pg_db: TestDB) -> None:
    for sch in ("desk", "core"):
        await pg_db.drop_schema(sch, cascade=True)

    tables: tuple[pgd.AnyTable, ...] = (
        Region,
        Dormitory,
        SpeciesType,
        LoyaltyTierType,
        Guest,
    )

    # 1. Plan & sync schema containing both commented (Guest) and uncommented tables.
    plan = await pgdm.plan_migration(pg_db, tables, schema="core", title="init_comments")
    set_comments = [op for op in plan.ops if isinstance(op, SetComment)]
    assert set_comments == [
        SetComment(table="desk.guest", comment=Guest.__pg_comment__),
        SetComment(table="desk.guest", column="email", comment=Guest.email.comment),
    ]
    create_guest_i = next(
        i
        for i, op in enumerate(plan.ops)
        if isinstance(op, pgdm.CreateTable) and op.table.name == "guest"
    )
    first_comment_i = next(i for i, op in enumerate(plan.ops) if isinstance(op, SetComment))
    assert create_guest_i < first_comment_i

    rec = await pgdm.sync_schema(pg_db, tables, schema="core", title="init_comments")
    assert rec is not None

    # 2. Introspect live PG in 2 RTTs (0 extra RTTs for pg_description) with 100% SQL AST cov.
    with SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm.migrate",))) as cov:
        async with pg_db.trace() as tr_all:
            live_all = await introspect_schemas(
                pg_db,
                ("core", "desk"),
                default_schema="core",
                type_tables=(SpeciesType, LoyaltyTierType),
            )
        async with pg_db.trace() as tr_core:
            live_core = await pgdm.introspect_schema(
                pg_db, "core", type_tables=(SpeciesType, LoyaltyTierType)
            )

    assert tr_all.rtts == 2
    assert tr_core.rtts == 2

    report = cov.report()
    assert report.probe_error_queries == ()
    assert report.unacknowledged_unprobeable_queries == ()
    desc_queries = [q for q in report.queries if "pg_description" in q.sql]
    assert len(desc_queries) == 1
    assert desc_queries[0].total_count == 6
    assert desc_queries[0].covered_count == 6
    assert desc_queries[0].missed_branches == ()

    guest_live = live_all.tables["desk.guest"]
    assert guest_live.comment == Guest.__pg_comment__
    guest_cols = guest_live.column_map()
    assert guest_cols["email"].comment == Guest.email.comment
    assert guest_cols["first_name"].comment is None
    assert live_core.tables["region"].comment is None
    assert live_core.tables["species_type"].comment is None

    # 3. Immediate re-plan and drift check yield 0 ops / 0 drift.
    replan = await pgdm.plan_migration(pg_db, tables, schema="core")
    assert replan.ops == ()
    assert replan.is_empty
    assert (await pgdm.check_drift(pg_db, schema="core", tables=tables)).in_sync

    # 4. Evolve comments via upgrade_schema: update table/col, add TypeTable & new col comments.
    m_evolve = pgdm.Migration(
        version="20260810_000001",
        title="evolve_comments",
        ops=(
            SetComment(table=Guest, comment="Guest directory (v2)."),
            SetComment(table=Guest, column=Guest.email, comment="Verified guest email address."),
            SetComment(table=SpeciesType, comment="Elephant species lookup."),
            SetComment(
                table=SpeciesType,
                column=SpeciesType.code,
                comment="Canonical lowercase species code.",
            ),
            pgdm.AddColumn(
                table=Region,
                column=pgdm.ColumnSnapshot(
                    name="description",
                    pg_type="text",
                    nullable=True,
                    comment="Optional operator notes for this region.",
                ),
            ),
            SetComment(
                table=Region,
                column="description",
                comment="Optional operator notes for this region.",
            ),
        ),
    )
    await pgdm.upgrade_schema(
        pg_db,
        (m_evolve,),
        schema="core",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk")),
    )

    live_after_evolve = await introspect_schemas(
        pg_db, ("core", "desk"), default_schema="core", type_tables=(SpeciesType, LoyaltyTierType)
    )
    assert live_after_evolve.tables["desk.guest"].comment == "Guest directory (v2)."
    assert (
        live_after_evolve.tables["desk.guest"].column_map()["email"].comment
        == "Verified guest email address."
    )
    assert live_after_evolve.tables["core.species_type"].comment == "Elephant species lookup."
    assert (
        live_after_evolve.tables["core.species_type"].column_map()["code"].comment
        == "Canonical lowercase species code."
    )
    assert (
        live_after_evolve.tables["core.region"].column_map()["description"].comment
        == "Optional operator notes for this region."
    )

    # Updating one comment in desired snapshot emits exactly 1 SetComment op.
    desired_one_update = replace(
        live_after_evolve,
        tables={
            **live_after_evolve.tables,
            "core.species_type": replace(
                live_after_evolve.tables["core.species_type"],
                comment="Elephant species lookup (revised).",
            ),
        },
    )
    one_upd_ops = pgdm.diff_snapshots(live_after_evolve, desired_one_update)
    assert one_upd_ops == (
        SetComment(table="core.species_type", comment="Elephant species lookup (revised)."),
    )

    # 5. Clear comments (COMMENT ON ... IS NULL) and verify 0-op convergence afterward.
    m_clear = pgdm.Migration(
        version="20260810_000002",
        title="clear_comments",
        ops=(
            SetComment(table=Guest, comment=None),
            SetComment(table=Guest, column=Guest.email, comment=None),
            SetComment(table=SpeciesType, comment=None),
            SetComment(table=SpeciesType, column=SpeciesType.code, comment=None),
            SetComment(table=Region, column="description", comment=None),
        ),
    )
    await pgdm.upgrade_schema(
        pg_db,
        (m_evolve, m_clear),
        schema="core",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk")),
    )

    live_cleared = await introspect_schemas(
        pg_db, ("core", "desk"), default_schema="core", type_tables=(SpeciesType, LoyaltyTierType)
    )
    assert live_cleared.tables["desk.guest"].comment is None
    assert live_cleared.tables["desk.guest"].column_map()["email"].comment is None
    assert live_cleared.tables["core.species_type"].comment is None
    assert live_cleared.tables["core.species_type"].column_map()["code"].comment is None
    assert live_cleared.tables["core.region"].column_map()["description"].comment is None

    # Diffing live_cleared against desired without comments is 0 ops (and hashes match).
    expected_cleared = replace(
        live_after_evolve,
        tables={
            k: replace(
                tbl,
                comment=None,
                columns=tuple(replace(c, comment=None) for c in tbl.columns),
            )
            for k, tbl in live_after_evolve.tables.items()
        },
    )
    assert pgdm.diff_snapshots(live_cleared, expected_cleared) == ()
    assert live_cleared.canonical_hash() == expected_cleared.canonical_hash()


async def test_create_all_comment_parity_with_plan_migration(pg_db: TestDB) -> None:
    for sch in ("desk", "core"):
        await pg_db.drop_schema(sch, cascade=True)

    tables: tuple[pgd.AnyTable, ...] = (SpeciesType, LoyaltyTierType, Guest)
    await pg_db.create_all(*tables)

    # Comments written by create_all() match snapshot_from_tables() with 0 migration ops.
    plan = await pgdm.plan_migration(pg_db, tables, schema="core")
    assert plan.ops == ()
    assert plan.is_empty
    live = await introspect_schemas(
        pg_db, ("core", "desk"), default_schema="core", type_tables=(SpeciesType, LoyaltyTierType)
    )
    assert live.tables["desk.guest"].comment == Guest.__pg_comment__
    assert live.tables["desk.guest"].column_map()["email"].comment == Guest.email.comment
    assert live.tables["core.species_type"].comment is None

"""Required extensions (`btree_gist` for scalar WITHOUT OVERLAPS keys) on a stock database.

Uses a clean `template0` database created over the native wire protocol so no pre-installed
extensions mask a missing `CREATE EXTENSION btree_gist`.
"""

import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.model import Extension
from pgdorm.testing import PgContainerInfo
from tests.test_support.dorm import (
    Dormitory,
    Rate,
    Region,
    RoomCategoryType,
)
from tests.test_support.fixtures import worker_db_dsn
from tests.test_support.model_fixtures import (
    RangeOnlyBooking,
    RangeOnlySlot,
)

pytestmark = pytest.mark.integration

_EXT_TABLES: tuple[pgd.AnyTable, ...] = (
    Region,
    Dormitory,
    RoomCategoryType,
    Rate,
)


@pytest.fixture
async def fresh_pool(
    pg_info: PgContainerInfo, admin_pool: pgd.Pool, request: pytest.FixtureRequest
) -> AsyncIterator[pgd.Pool]:
    db_name = f"ext_{uuid.uuid4().hex[:12]}"
    schema = f"ext_{request.node.name[-20:].lower()}"
    await admin_pool.create_database(db_name, template="template0")
    db_dsn = worker_db_dsn(pg_info, db_name)
    try:
        async with await pgd.Pool.connect(
            db_dsn, search_path=schema, pool_mode=pg_info.pool_mode
        ) as pool:
            await pool.create_schema(schema)
            yield pool
    finally:
        await admin_pool.drop_database(db_name, if_exists=True, force=True)


async def _installed(pool: pgd.Pool) -> set[str]:
    rows = await pool.all(pgd.select(pgm_catalog.PgExtension))
    return {r.extname for r in rows}


async def test_sync_plans_extension_first_and_drift_tracks_it(fresh_pool: pgd.Pool) -> None:
    tables = _EXT_TABLES
    await pgdm.ensure_pgdorm_schema(fresh_pool)
    assert "btree_gist" not in await _installed(fresh_pool)
    plan = await pgdm.plan_migration(fresh_pool, tables)
    ext_idx = next(i for i, op in enumerate(plan.ops) if op.op_kind == "create_extension")
    tbl_idx = next(i for i, op in enumerate(plan.ops) if op.op_kind == "create_table")
    assert ext_idx < tbl_idx
    rec = await pgdm.sync_schema(fresh_pool, tables, title="init")
    assert rec is not None
    assert (await pgdm.plan_migration(fresh_pool, tables)).is_empty
    assert (await pgdm.check_drift(fresh_pool, tables=tables)).in_sync
    assert "btree_gist" in await _installed(fresh_pool)


async def test_create_all_installs_btree_gist_before_the_temporal_table(
    fresh_pool: pgd.Pool,
) -> None:
    executed = await fresh_pool.create_all(*_EXT_TABLES)
    assert executed[0] == "CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public"
    assert "btree_gist" in await _installed(fresh_pool)
    # Idempotent: a second schema in the same database reuses the installed extension.
    assert (await fresh_pool.create_all(*_EXT_TABLES))[0].startswith("CREATE EXTENSION")


async def test_period_fk_and_exclude_live_lifecycle_introspect_diff_and_rollback(
    fresh_pool: pgd.Pool,
) -> None:
    tables: tuple[pgd.AnyTable, ...] = (RangeOnlySlot, RangeOnlyBooking)
    await pgdm.ensure_pgdorm_schema(fresh_pool)

    # 1. sync_schema creates PERIOD FK + EXCLUDE + GiST auto-FK index cleanly on PG 18 & 19.
    rec = await pgdm.sync_schema(fresh_pool, tables, title="init_temporal_fk_and_exclude")
    assert rec is not None
    assert (await pgdm.plan_migration(fresh_pool, tables)).is_empty
    assert (await pgdm.check_drift(fresh_pool, tables=tables)).in_sync

    # 2. Live catalog introspection populates FkSnapshot.period and TableSnapshot.excludes.
    live = await pgdm.introspect_schema(fresh_pool, "ext")
    booking_tbl = live.tables["range_only_booking"]
    assert len(booking_tbl.foreign_keys) == 1
    live_fk = booking_tbl.foreign_keys[0]
    assert live_fk.period is True
    assert live_fk.validated is True
    assert any(
        idx.columns == ("span", "during") and idx.using == "gist" for idx in booking_tbl.indexes
    )
    assert len(booking_tbl.excludes) == 1
    live_ex = booking_tbl.excludes[0]
    assert live_ex.using == "gist"
    assert live_ex.elements == (("during", "&&"),)
    assert live_ex.where_sql is None

    # 3. Database enforces BOTH the PERIOD FK and the EXCLUDE constraint.
    slot_span = pgd.Range(date(2026, 1, 1), date(2026, 1, 31))
    await fresh_pool.execute(
        pgd.insert(RangeOnlySlot).values(
            RangeOnlySlot(
                span=slot_span,
                during=pgd.Range(date(2026, 1, 1), date(2026, 1, 10)),
            )
        )
    )
    await fresh_pool.execute(
        pgd.insert(RangeOnlyBooking).values(
            RangeOnlyBooking(
                span=slot_span,
                during=pgd.Range(date(2026, 1, 2), date(2026, 1, 5)),
            )
        )
    )
    # Outside parent range -> FK violation.
    with pytest.raises(pgd.ForeignKeyViolationError):
        await fresh_pool.execute(
            pgd.insert(RangeOnlyBooking).values(
                RangeOnlyBooking(
                    span=slot_span,
                    during=pgd.Range(date(2026, 1, 8), date(2026, 1, 15)),
                )
            )
        )
    # Overlapping booking -> exclusion violation (SQLSTATE 23P01).
    with pytest.raises(pgd.PostgresError) as exc_info:
        await fresh_pool.execute(
            pgd.insert(RangeOnlyBooking).values(
                RangeOnlyBooking(
                    span=slot_span,
                    during=pgd.Range(date(2026, 1, 4), date(2026, 1, 7)),
                )
            )
        )
    assert exc_info.value.sqlstate == "23P01"

    # 4. Drop + re-add PERIOD FK and EXCLUDE (including a partial WHERE EXCLUDE) via upgrade_schema.
    m_drop = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="drop_period_fk_and_exclude",
        ops=(
            pgdm.DropConstraint(
                table=RangeOnlyBooking,
                name=live_fk.name,
                constraint_kind=pgdm.enums.ConstraintKind.FK,
            ),
            pgdm.DropConstraint(table=RangeOnlyBooking, name=live_ex.name),
        ),
    )
    await pgdm.upgrade_schema(
        fresh_pool,
        (m_drop,),
        schema="ext",
        tables=tables,
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    mid = await pgdm.introspect_schema(fresh_pool, "ext")
    assert mid.tables["range_only_booking"].foreign_keys == ()
    assert mid.tables["range_only_booking"].excludes == ()

    partial_ex = pgdm.ExcludeSnapshot(
        name="ex_range_only_partial",
        using="gist",
        elements=(("span", "&&"),),
        where_sql="NOT isempty(during)",
    )
    m_readd = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="readd_period_fk_and_exclude",
        ops=(
            pgdm.AddForeignKey(table=RangeOnlyBooking, fk=live_fk),
            pgdm.AddExclude(table=RangeOnlyBooking, exclude=live_ex),
            pgdm.AddExclude(table=RangeOnlyBooking, exclude=partial_ex),
        ),
    )
    await pgdm.upgrade_schema(
        fresh_pool,
        (m_drop, m_readd),
        schema="ext",
        tables=tables,
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    restored = await pgdm.introspect_schema(fresh_pool, "ext")
    assert restored.tables["range_only_booking"].foreign_keys[0].period is True
    assert restored.tables["range_only_booking"].foreign_keys[0].validated is True
    ex_by_name = {ex.name: ex for ex in restored.tables["range_only_booking"].excludes}
    assert live_ex.name in ex_by_name
    assert ex_by_name["ex_range_only_partial"].where_sql is not None

    # Canonicalize partial EXCLUDE WHERE against PG and confirm zero diff!
    canon = await pgdm.canonicalize_snapshot_with_pg(fresh_pool, restored)
    assert pgdm.diff_snapshots(restored, restored, canonical_desired=canon) == ()

    # Drop the extra partial EXCLUDE and confirm sync_schema/plan_migration returns in-sync.
    m_cleanup = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="drop_partial_exclude",
        ops=(pgdm.DropConstraint(table=RangeOnlyBooking, name="ex_range_only_partial"),),
    )
    await pgdm.upgrade_schema(
        fresh_pool,
        (m_drop, m_readd, m_cleanup),
        schema="ext",
        tables=tables,
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    assert (await pgdm.plan_migration(fresh_pool, tables)).is_empty
    assert (await pgdm.check_drift(fresh_pool, tables=tables)).in_sync


async def test_registry_extensions_index_storage_params_and_apply_ddl_sequence(
    fresh_pool: pgd.Pool,
) -> None:
    reg = pgd.Registry(Region, extensions=(Extension("pg_trgm"),))
    app = pgdm.MigrationApp(reg)
    assert "pg_trgm" not in await _installed(fresh_pool)

    plan = await app.plan(fresh_pool)
    assert any(isinstance(op, pgdm.CreateExtension) and op.name == "pg_trgm" for op in plan.ops)
    rec = await app.sync(fresh_pool, title="init_region_with_trgm")
    assert rec is not None
    assert "pg_trgm" in await _installed(fresh_pool)
    assert (await app.check_drift(fresh_pool)).in_sync

    # apply_ddl accepts variadic MigrationOp args and rejects non-ops with TypeError.
    tuned_idx = pgdm.IndexSnapshot(
        name="ix_region_name_ff80",
        columns=("name",),
        using="btree",
        storage_params=(("fillfactor", "80"),),
    )
    ddl_plan = await pgdm.apply_ddl(
        fresh_pool,
        pgdm.CreateIndex(table="region", index=tuned_idx),
        pgdm.AnalyzeTable(table="region"),
        schema="core",
        online=False,
    )
    assert len(ddl_plan.steps) == 2
    assert "WITH (fillfactor = 80)" in (ddl_plan.steps[0].sql or "")

    with pytest.raises(TypeError, match="apply_ddl"):
        await pgdm.apply_ddl(fresh_pool, "not_a_migration_op")  # ty: ignore[invalid-argument-type]

    # Live introspection reads pg_class.reloptions into IndexSnapshot.storage_params.
    live = await pgdm.introspect_schema(fresh_pool, "core")
    live_idx = next(i for i in live.tables["region"].indexes if i.name == "ix_region_name_ff80")
    assert live_idx.storage_params == (("fillfactor", "80"),)

    # Diffing storage_params: matching is empty, changing fillfactor emits drop + create.
    assert pgdm.diff_snapshots(live, live) == ()
    retuned_tbl = replace(
        live.tables["region"],
        indexes=tuple(
            replace(i, storage_params=(("fillfactor", "70"),))
            if i.name == "ix_region_name_ff80"
            else i
            for i in live.tables["region"].indexes
        ),
    )
    retune_ops = pgdm.diff_snapshots(
        live, replace(live, tables={**live.tables, "region": retuned_tbl})
    )
    assert [op.op_kind for op in retune_ops] == ["drop_index", "create_index"]


class _RollbackProbeError(Exception):
    pass


async def _probe_create_extension(pool: pgd.Pool, ext_name: str) -> None:
    async with pool.transaction() as tx:
        await pgdm.apply_ddl(tx, pgdm.CreateExtension(name=ext_name))
        raise _RollbackProbeError


async def _extension_available(pool: pgd.Pool, ext_name: str) -> bool:
    try:
        await _probe_create_extension(pool, ext_name)
    except _RollbackProbeError:
        return True
    except pgd.PostgresError as exc:
        if exc.sqlstate == "0A000":
            return False
        raise
    return True


async def test_non_public_schema_pgvector_type_and_hnsw_opclass_convergence(
    fresh_pool: pgd.Pool,
) -> None:
    if not await _extension_available(fresh_pool, "vector"):
        pytest.skip("pgvector extension not available on this PostgreSQL server")

    assert "vector" not in await _installed(fresh_pool)
    tbl_v1 = pgdm.TableSnapshot(
        name="embedding",
        schema="vault",
        columns=(
            pgdm.ColumnSnapshot(
                name="embedding_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="v", pg_type="vector(3)"),
            pgdm.ColumnSnapshot(name="score", pg_type="integer", default_sql="0"),
        ),
        primary_key_columns=("embedding_id",),
        primary_key_name="pk__embedding__embedding_id",
        indexes=(
            pgdm.IndexSnapshot(
                name="ix__embedding__v__cos",
                columns=("v",),
                using="hnsw",
                opclasses=("public.vector_cosine_ops",),
                storage_params=(("ef_construction", "64"), ("m", "16")),
            ),
            pgdm.IndexSnapshot(
                name="ix__embedding__v__ip",
                columns=("v",),
                using="hnsw",
                opclasses=("public.vector_ip_ops",),
                storage_params=(("ef_construction", "64"), ("m", "16")),
            ),
        ),
    )
    snap_v1 = pgdm.SchemaSnapshot(
        schema="vault",
        schemas=("vault",),
        tables={"embedding": tbl_v1},
        extensions=("vector",),
    )
    empty = pgdm.SchemaSnapshot(schema="vault", tables={})
    # Pre-install canonicalization skips tables with uninstalled extension types cleanly.
    canon_v1 = await pgdm.canonicalize_snapshot_with_pg(
        fresh_pool, snap_v1, installed_extensions=frozenset({"plpgsql"})
    )
    plan_v1 = pgdm.compile_plan(
        pgdm.diff_snapshots(empty, snap_v1),
        schema="vault",
        title="init_vault_vectors",
        target_snapshot=canon_v1,
        current_snapshot=empty,
    )
    m_v1 = pgdm.Migration(
        version=plan_v1.version,
        title=plan_v1.title,
        ops=plan_v1.ops,
        after_snapshot_hash=plan_v1.after_snapshot_hash,
    )
    applied = await pgdm.upgrade_schema(fresh_pool, [m_v1], schema="vault", schemas=("vault",))
    assert len(applied) == 1

    # Live catalog returns public.vector(3) and unqualified vector_*_ops; zero diff & zero drift!
    live_v1 = await pgdm.introspect_schema(fresh_pool, "vault")
    assert {c.name: c.pg_type for c in live_v1.tables["embedding"].columns}["v"] == (
        "public.vector(3)"
    )
    assert pgdm.diff_snapshots(live_v1, snap_v1) == ()
    assert (await pgdm.check_drift(fresh_pool, schema="vault", schemas=("vault",))).in_sync

    # Adding an unrelated column must NOT drop & recreate unchanged HNSW indexes!
    tbl_v2 = replace(
        tbl_v1,
        columns=(
            *tbl_v1.columns,
            pgdm.ColumnSnapshot(name="label", pg_type="text", nullable=True),
        ),
    )
    snap_v2 = replace(snap_v1, tables={"embedding": tbl_v2})
    canon_v2 = await pgdm.canonicalize_snapshot_with_pg(
        fresh_pool, snap_v2, installed_extensions=frozenset(live_v1.extensions)
    )
    ops_v2 = pgdm.diff_snapshots(live_v1, snap_v2, canonical_desired=canon_v2)
    assert [op.op_kind for op in ops_v2] == ["add_column"]

    plan_v2 = pgdm.compile_plan(
        ops_v2,
        schema="vault",
        title="add_label",
        current_snapshot=live_v1,
        target_snapshot=canon_v2,
    )
    m_v2 = pgdm.Migration(
        version=plan_v2.version,
        title=plan_v2.title,
        ops=plan_v2.ops,
        before_snapshot_hash=plan_v2.before_snapshot_hash,
        after_snapshot_hash=plan_v2.after_snapshot_hash,
    )
    applied_v2 = await pgdm.upgrade_schema(
        fresh_pool, [m_v1, m_v2], schema="vault", schemas=("vault",)
    )
    assert len(applied_v2) == 1
    assert (await pgdm.check_drift(fresh_pool, schema="vault", schemas=("vault",))).in_sync

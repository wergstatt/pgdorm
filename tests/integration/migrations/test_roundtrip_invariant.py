"""Closed-world 6-hop migration roundtrip invariant against live PostgreSQL 19."""

from dataclasses import replace
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    DORM_CORE_TABLES,
    TYPE_DORM_TABLES,
    DoorEvent,
    Dormitory,
    RoomAvailability,
    RoomCategory,
    Species,
)
from tests.test_support.model_fixtures import (
    CollatedEntry,
    MemberProfile,
    ScheduleBooking,
    ScheduleSlot,
)
from tests.test_support.rbac_fixtures import (
    APP_ROLE,
    APP_ROLE_GRANTS,
    AppendOnlyAuditEntry,
    Document,
    Member,
    MembershipWindow,
    Workspace,
)

pytestmark = pytest.mark.integration

_ROUNDTRIP_TABLES: tuple[pgd.AnyTable, ...] = (
    *DORM_CORE_TABLES,
    RoomAvailability,
    Workspace,
    Document,
    Member,
    AppendOnlyAuditEntry,
    MembershipWindow,
    MemberProfile,
    ScheduleSlot,
    ScheduleBooking,
    CollatedEntry,
)
_ROUNDTRIP_SCHEMAS: tuple[str, ...] = (
    "core",
    "desk",
    "ext",
    "ops",
    "public",
    "security",
    "workspace",
)


async def test_closed_world_six_hop_dormitory_roundtrip_live_pg19(
    pg_db: TestDB, tmp_path: Path
) -> None:
    """Assert model -> DDL -> PG 19 introspect -> diff -> render -> replay -> historical_table."""
    for sch in ("core", "desk", "ext", "ops", "security", "workspace"):
        await pg_db.drop_schema(sch, cascade=True)

    # Hop 1: Model Registry -> desired SchemaSnapshot (covers TypeTables, unlogged, partitions,
    # deferrable/PERIOD FKs, EXCLUDE, GIN/expression/partial indexes, stored+virtual generated
    # columns, collations, JSONB, comments, RLS/policies, roles, and grants).
    reg = pgd.Registry(*_ROUNDTRIP_TABLES, roles={APP_ROLE: APP_ROLE_GRANTS})
    desired = pgdm.snapshot_from_tables(reg, schema="core")
    empty = pgdm.SchemaSnapshot(schema="core", tables={})

    # Hop 2: diff_snapshots + imperative lifecycle ops (partitions) -> PG 19.
    base_ops = pgdm.diff_snapshots(empty, desired)
    lifecycle_ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.CreatePartitions(
            table=DoorEvent,
            partitions=(
                (
                    "door_event_2026",
                    pgd.PartitionBounds.range(
                        datetime(2026, 1, 1, tzinfo=UTC),
                        datetime(2027, 1, 1, tzinfo=UTC),
                    ),
                ),
                ("door_event_default", pgd.PartitionBounds.default()),
            ),
        ),
    )
    full_ops = (*base_ops, *lifecycle_ops)
    plan = pgdm.compile_plan(
        full_ops,
        schema="core",
        version="20261221_000001",
        title="closed_world_roundtrip",
    )

    # Hop 4 (render -> disk -> discover_migrations, zero live model imports):
    rendered = pgdm.render_python_migration(plan)
    assert '"unmanaged_indexes"' not in rendered
    assert '"preserved_constraints"' not in rendered
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / f"{plan.slug}.py").write_text(rendered, encoding="utf-8")
    discovered = pgdm.discover_migrations(mig_dir)
    assert len(discovered) == 1
    rendered_mig = discovered[0]

    # Apply the rendered migration directly against live PostgreSQL 19.
    applied = await pgdm.upgrade_schema(
        pg_db,
        discovered,
        schema="core",
        schemas=_ROUNDTRIP_SCHEMAS,
        tables=reg,
    )
    assert len(applied) == 1

    # Hop 3: Live PG 19 introspection -> zero diff ops, exact canonical hash parity, clean drift.
    live = await pgm_catalog.introspect_schemas(
        pg_db,
        _ROUNDTRIP_SCHEMAS,
        default_schema="core",
        type_tables=TYPE_DORM_TABLES,
        roles=(APP_ROLE.name,),
    )
    canon = await pgdm.canonicalize_snapshot_with_pg(pg_db, desired)
    assert pgdm.diff_snapshots(live, desired, canonical_desired=canon) == ()
    assert replace(live, extensions=canon.extensions).canonical_hash() == canon.canonical_hash()
    followup_plan = await pgdm.plan_migration(
        pg_db,
        reg,
        schema="core",
        schemas=_ROUNDTRIP_SCHEMAS,
    )
    assert followup_plan.ops == ()
    drift = await pgdm.check_drift(
        pg_db,
        schema="core",
        schemas=_ROUNDTRIP_SCHEMAS,
        tables=reg,
    )
    assert drift.in_sync, f"Unexpected roundtrip drift: {drift.items}"

    # Hop 5: Offline replay of the rendered migration reproduces the exact desired snapshot.
    replayed = pgdm.replay_migrations_to_snapshot(
        (rendered_mig,),
        schema="core",
        schemas=_ROUNDTRIP_SCHEMAS,
    )
    assert replayed.canonical_hash() == desired.canonical_hash()
    assert pgdm.diff_snapshots(replayed, desired) == ()

    # Hop 6: Frozen historical_table() succeeds on EVERY replayed table and executes typed DML.
    hist_tables = pgdm.SnapshotTables(replayed)
    for tname in sorted(replayed.tables):
        h_cls = hist_tables[tname]
        assert h_cls.__pg_table__ == replayed.tables[tname].name
        assert h_cls.__pg_unlogged__ is replayed.tables[tname].unlogged

    h_collated = hist_tables["public.collated_entry"]
    assert h_collated.__pg_columns__["label"].collation == "C"
    assert h_collated.__pg_columns__["icu_label"].collation == '"en-US-x-icu"'
    h_profile = hist_tables["ext.member_profile"]
    assert any(str(ix.using) == "gin" for ix in h_profile._to_ir_spec().indexes)
    assert hist_tables["ops.room_availability"].__pg_unlogged__ is True

    # Live typed DML through historical handles + live append-only trigger enforcement.
    h_region = hist_tables["core.region"]
    h_dorm = hist_tables["core.dormitory"]
    h_room = hist_tables["ops.room"]
    h_door = hist_tables["security.door_event"]
    reg_id = await pg_db.scalar(
        pgd.insert(h_region)
        .values({"code": "RT", "name": "Roundtrip Reserve"}, by_name=True)
        .returning(hist_tables.col("core.region", "region_id"))
    )
    dorm_id = await pg_db.scalar(
        pgd.insert(h_dorm)
        .values(
            {
                "region_id": reg_id,
                "code": "NTH1",
                "name": "North Trunk Hall",
                "city": "Nairobi",
                "country": "KE",
                "timezone": "Africa/Nairobi",
                "check_in": time(14, 0),
                "check_out": time(11, 0),
                "opened_on": date(2024, 1, 15),
            },
            by_name=True,
        )
        .returning(hist_tables.col("core.dormitory", "dormitory_id"))
    )
    room_id = await pg_db.scalar(
        pgd.insert(h_room)
        .values(
            {
                "dormitory_id": dorm_id,
                "number": "101",
                "floor": 1,
                "room_category_type_id": RoomCategory.PENTHOUSE.value,
                "max_guests": 2,
                "amenities": ["mud_pool"],
            },
            by_name=True,
        )
        .returning(hist_tables.col("ops.room", "room_id"))
    )
    await pg_db.execute(
        pgd.insert(h_door).values(
            {
                "scanned_at": datetime(2026, 6, 15, 12, 0, tzinfo=UTC),
                "dormitory_id": dorm_id,
                "room_id": room_id,
                "badge_code": "B-001",
                "species_type_id": Species.SAVANNA.value,
                "granted": True,
                "weight_kg": 4200.0,
                "tariff_eur": Decimal("120.00"),
                "tags": ["vip"],
            },
            by_name=True,
        )
    )
    count = await pg_db.scalar(pgd.select(h_door).columns(pgd.func("count", pgd.lit(1))))
    assert count == 1

    # Append-only guard blocks UPDATE/DELETE at build time, AND the live PG trigger rejects them.
    audit_row = await pg_db.one(
        pgd.insert(AppendOnlyAuditEntry)
        .values(AppendOnlyAuditEntry(event_code="rt-1", payload="roundtrip_check"))
        .returning(AppendOnlyAuditEntry)
    )
    with pytest.raises(pgd.errors.UnsafeDmlError, match="append-only"):
        pgd.update(AppendOnlyAuditEntry)
    h_audit = hist_tables["workspace.append_only_audit_entry"]
    h_audit_id = hist_tables.col("workspace.append_only_audit_entry", "append_only_audit_entry_id")
    with pytest.raises(pgd.errors.PostgresError, match="append-only"):
        await pg_db.execute(
            pgd.update(h_audit)
            .set(payload="Tampered")
            .where(h_audit_id == audit_row.append_only_audit_entry_id)
        )
    with pytest.raises(pgd.errors.PostgresError, match="append-only"):
        await pg_db.execute(
            pgd.delete(h_audit).where(h_audit_id == audit_row.append_only_audit_entry_id)
        )
    assert isinstance(reg_id, int)
    assert await pg_db.scalar(pgd.select(Dormitory).columns(Dormitory.name)) == "North Trunk Hall"


async def test_index_introspection_order_keyword_column_names_live(pg_db: TestDB) -> None:
    """Indexes on columns named `description`/`desc`/`nulls_first` roundtrip with zero rebuild."""
    from pgdorm.enums import IndexOrder
    from tests.test_support.model_fixtures import IndexOrderEdgeItem

    await pgdm.sync_schema(pg_db, [IndexOrderEdgeItem], schema="ext")
    followup = await pgdm.plan_migration(pg_db, [IndexOrderEdgeItem], schema="ext")
    assert followup.ops == (), f"Unexpected index rebuild ops: {followup.ops}"

    drift = await pgdm.check_drift(pg_db, schema="ext", tables=[IndexOrderEdgeItem])
    assert drift.in_sync, f"Unexpected drift: {drift.items}"

    snap = await pgdm.introspect_schema(pg_db, "ext")
    by_name = {ix.name: ix for ix in snap.tables["index_order_edge_item"].indexes}
    assert by_name["ix_edge_all_orders"].column_orders == (
        IndexOrder.ASC_NULLS_FIRST,
        IndexOrder.DESC,
        IndexOrder.DESC_NULLS_LAST,
    )
    assert by_name["ix_edge_expr_asc"].column_orders == ()
    assert by_name["ix_edge_expr_orders"].column_orders == (
        IndexOrder.DESC,
        IndexOrder.DESC_NULLS_LAST,
        IndexOrder.ASC_NULLS_FIRST,
    )
    plain = [ix for name, ix in by_name.items() if not name.startswith("ix_edge_")]
    assert len(plain) == 3
    assert all(ix.column_orders == () for ix in plain)

    # Also verify live PG introspection on quoted keyword/spaced columns ("desc", "nulls first").
    kw_tbl = pgdm.TableSnapshot(
        name="kw_order_live",
        schema="ext",
        columns=(
            pgdm.ColumnSnapshot(name="id", pg_type="integer", nullable=False, primary_key=True),
            pgdm.ColumnSnapshot(name="desc", pg_type="text", nullable=False),
            pgdm.ColumnSnapshot(name="nulls first", pg_type="text", nullable=False),
        ),
        primary_key_columns=("id",),
        indexes=(
            pgdm.IndexSnapshot(name="ix_kw_desc_asc", columns=("desc",)),
            pgdm.IndexSnapshot(name="ix_kw_nf_asc", columns=("nulls first",)),
            pgdm.IndexSnapshot(
                name="ix_kw_both_orders",
                columns=("desc", "nulls first"),
                column_orders=(IndexOrder.DESC_NULLS_LAST, IndexOrder.ASC_NULLS_FIRST),
            ),
        ),
    )
    await pgdm.apply_ddl(pg_db, pgdm.CreateTable(table=kw_tbl), schema="ext")
    kw_snap = (await pgdm.introspect_schema(pg_db, "ext")).tables["kw_order_live"]
    kw_ix = {ix.name: ix for ix in kw_snap.indexes}
    assert kw_ix["ix_kw_desc_asc"].columns == ("desc",)
    assert kw_ix["ix_kw_desc_asc"].column_orders == ()
    assert kw_ix["ix_kw_nf_asc"].columns == ("nulls first",)
    assert kw_ix["ix_kw_nf_asc"].column_orders == ()
    assert kw_ix["ix_kw_both_orders"].columns == ("desc", "nulls first")
    assert kw_ix["ix_kw_both_orders"].column_orders == (
        IndexOrder.DESC_NULLS_LAST,
        IndexOrder.ASC_NULLS_FIRST,
    )

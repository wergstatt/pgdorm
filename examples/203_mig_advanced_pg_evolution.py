# Advanced PG evolution: SyncTypeTable, deferrable/self FKs, RLS policies, and partitioned tables.

import asyncio
from datetime import date, datetime
from enum import Enum, IntEnum
from uuid import UUID

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL

SCHEMA = "ex_mig_advanced_pg_evolution"


class SuiteTierV1(IntEnum):
    STANDARD = 1
    DELUXE = 2


class SuiteTierV2(IntEnum):
    CLASSIC = 1
    DELUXE = 2
    PENTHOUSE = 3


class HubRegion(Enum):
    LISBON = UUID("00000000-0000-0000-0000-000000000001")
    PORTO = UUID("00000000-0000-0000-0000-000000000002")


class HubRegionType(pg.TypeTable, enum=HubRegion):
    hub_region_type_id: pg.Col[HubRegion] = pg.pk()


class V1:
    class SuiteTierType(pg.TypeTable, enum=SuiteTierV1):
        suite_tier_type_id: pg.Col[SuiteTierV1] = pg.pk()


class V2:
    class SuiteTierType(pg.TypeTable, enum=SuiteTierV2):
        suite_tier_type_id: pg.Col[SuiteTierV2] = pg.pk()


class EstateWing(pg.Table):
    estate_wing_id: pg.Col[int] = pg.pk(default=pg.identity())
    parent_wing_id: pg.Col[int | None] = pg.col(default=None)
    hub_region_type_id: pg.Col[HubRegion] = pg.fk(HubRegionType.hub_region_type_id)
    code: pg.Col[str] = pg.col(unique=True)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.parent_wing_id,),
                ref_cols=(cls.estate_wing_id,),
                on_delete=pg.enums.OnDelete.SET_NULL,
            ),
        )


class WingBadge(pg.Table):
    wing_badge_id: pg.Col[int] = pg.pk(default=pg.identity())
    estate_wing_id: pg.Col[int] = pg.fk(
        EstateWing.estate_wing_id,
        on_delete=pg.enums.OnDelete.CASCADE,
        deferrable=True,
        initially_deferred=True,
    )
    tenant_code: pg.Col[str] = pg.col()
    label: pg.Col[str] = pg.col()


class DoorScan(pg.Table):
    door_scan_id: pg.Col[int] = pg.pk(default=pg.identity())
    scanned_at: pg.Col[datetime] = pg.pk()
    badge_code: pg.Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.range(cls.scanned_at),)


class WingStay(pg.Table):
    estate_wing_id: pg.Col[int] = pg.fk(EstateWing.estate_wing_id)
    stay: pg.Col[pg.Range[date]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.estate_wing_id, cls.stay),)


M_RLS = pgm.Migration(
    version="0003_rls_policies",
    name="enable_badge_rls",
    ops=(
        pgm.enable_rls(WingBadge, force=True),
        pgm.create_policy(
            WingBadge,
            name="wing_badge_tenant_iso",
            using=WingBadge.tenant_code
            == pg.func("current_setting", "app.tenant", True, returns=str),
        ),
    ),
)


async def evolve_type_tables_lock_free(pool: pg.Pool) -> None:
    # Initial sync seeds BOTH INT4 and UUID TypeTables + self-FK, deferrable FK & partitioned table.
    v1_tables = (V1.SuiteTierType, HubRegionType, EstateWing, WingBadge, DoorScan)
    await pgm.sync_schema(pool, v1_tables, version="0001_estate_v1", name="estate_v1")

    # Evolve SuiteTierType V1 -> V2: rename STANDARD->CLASSIC & add PENTHOUSE with LockMode.NONE!
    v2_tables = (V2.SuiteTierType, HubRegionType, EstateWing, WingBadge, DoorScan)
    plan = await pgm.plan_migration(pool, v2_tables, version="0002_tiers_v2", name="tiers_v2")
    locks = [(s.op_kind, s.lock_mode.name) for s in plan.steps]
    print(f"type_table evolution locks: {locks}")
    # => type_table evolution locks: [('sync_type_table', 'NONE')]

    await pgm.sync_schema(pool, v2_tables, version="0002_tiers_v2", name="tiers_v2")
    tiers = await pool.all(
        pg.select(V2.SuiteTierType).order_by(V2.SuiteTierType.suite_tier_type_id.asc())
    )
    print(f"synced tiers: {[(t.suite_tier_type_id.value, t.code) for t in tiers]}")
    # => synced tiers: [(1, 'classic'), (2, 'deluxe'), (3, 'penthouse')]


async def deferrable_fk_and_rls_migrations(pool: pg.Pool) -> None:
    # DEFERRABLE INITIALLY DEFERRED lets child insert precede parent within one transaction!
    async with pool.transaction() as tx:
        await tx.insert(
            WingBadge(wing_badge_id=10, estate_wing_id=100, tenant_code="lisbon", label="Badge-A")
        )
        await tx.insert(
            EstateWing(
                estate_wing_id=100,
                hub_region_type_id=HubRegion.LISBON,
                code="NORTH",
            )
        )
    count = await pool.one(pg.select(WingBadge).columns(pg.count()))
    print(f"deferrable FK committed badges: {count[0]}")
    # => deferrable FK committed badges: 1

    # Apply EnableRls + CreatePolicy inside a versioned Migration!
    applied = await pgm.upgrade_schema(pool, (M_RLS,))
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    badge_rel = await pool.read_only().one(
        pg.select(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where((pgm.PgNamespace.nspname == schema_name) & (pgm.PgClass.relname == "wing_badge"))
    )
    live = await pgm.introspect_schema(
        pool, schema_name, type_tables=(V2.SuiteTierType, HubRegionType)
    )
    scan_snap = live.tables["door_scan"]
    print(f"rls applied={[r.version for r in applied]} relrowsecurity={badge_rel.relrowsecurity}")
    # => rls applied=['0003_rls_policies'] relrowsecurity=True
    print(f"partitioned door_scan={scan_snap.partition_by is not None}")
    # => partitioned door_scan=True


async def extensions_explicit_and_inferred(pool: pg.Pool) -> None:
    # 1. Explicit extension op in a versioned migration (e.g. pg_trgm, citext, ltree).
    m_ext = pgm.Migration(
        version="0004_trgm_ext",
        name="install_pg_trgm",
        ops=(pgm.CreateExtension(name="pg_trgm"),),
    )
    applied = await pgm.upgrade_schema(pool, (M_RLS, m_ext))
    print(f"explicit extension applied={[r.version for r in applied]}")
    # => explicit extension applied=['0004_trgm_ext']

    # 2. Automatic inference: adding a TemporalPrimaryKey table infers `btree_gist` automatically.
    v3_tables = (V2.SuiteTierType, HubRegionType, EstateWing, WingBadge, DoorScan, WingStay)
    plan = await pgm.plan_migration(pool, v3_tables, version="0005_wing_stay", name="wing_stay")
    op_kinds = [s.op_kind for s in plan.steps]
    print(f"temporal table plan ops={op_kinds}")
    # => temporal table plan ops=['create_table', 'create_table']
    m_stay = pgm.Migration(version="0005_wing_stay", name="wing_stay", ops=plan.ops)
    await pgm.upgrade_schema(pool, (M_RLS, m_ext, m_stay), tables=v3_tables)


async def run(pool: pg.Pool) -> None:
    await evolve_type_tables_lock_free(pool)
    await deferrable_fk_and_rls_migrations(pool)
    await extensions_explicit_and_inferred(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

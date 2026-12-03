# Brownfield adoption: audit_schema, scaffold_from_db (bind vs assimilate), AdoptionMap & phases.

import asyncio

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL

SCHEMA = "ex_mig_adopting_legacy_schemas"


class Legacy:
    # LEGACY: Tusk Inn (the acquired hostel next door) — plural names, bare `id` PKs, unindexed FK.
    class RoomKinds(pg.Table, strict_pk=False):
        id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str] = pg.col(unique=True)


class LegacyBunks:
    class Bunks(pg.Table, strict_pk=False):
        id: pg.Col[int] = pg.pk(default=pg.identity())
        room_kind_id: pg.Col[int] = pg.fk(
            Legacy.RoomKinds.id, on_delete=pg.enums.OnDelete.RESTRICT, auto_index=False
        )
        label: pg.Col[str] = pg.col()


class Assimilated:
    class RoomKind(pg.Table):
        room_kind_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str] = pg.col(unique=True)


class AssimilatedBunk:
    class Bunk(pg.Table):
        bunk_id: pg.Col[int] = pg.pk(default=pg.identity())
        room_kind_id: pg.Col[int] = pg.fk(
            Assimilated.RoomKind.room_kind_id, on_delete=pg.enums.OnDelete.RESTRICT
        )
        label: pg.Col[str] = pg.col()


async def audit_and_compare_scaffold_modes(pool: pg.Pool) -> None:
    # 1. Seed the acquired hostel's legacy schema with live rows.
    await pool.create_all(Legacy.RoomKinds, LegacyBunks.Bunks)
    kind = await pool.one(
        pg.insert(Legacy.RoomKinds)
        .values(Legacy.RoomKinds(code="top_bunk"))
        .returning(Legacy.RoomKinds)
    )
    await pool.execute(
        pg.insert(LegacyBunks.Bunks).values(
            LegacyBunks.Bunks(room_kind_id=kind.id, label="Bram's Top Bunk")
        )
    )

    # 2. Audit live pg_catalog: flags plural tables, bare `id` PKs, and unindexed FKs.
    report = await pgm.audit_schema(pool)
    codes = sorted({f.code for f in report.findings})
    print(f"audit migratable={report.migratable} blockers={len(report.blockers)}")
    # => audit migratable=True blockers=0
    print(f"findings: {codes}")
    # => findings: ['PK_NAME_MISMATCH', 'TABLE_NAME_PLURAL', 'TYPE_TABLE_CANDIDATE', 'UNINDEXED_FK']

    # 3. Compare Zero-DDL Bind vs Full Assimilation scaffolding.
    bind_scaf = await pgm.scaffold_from_db(pool, mode=pgm.enums.ScaffoldMode.BIND)
    assim_scaf = await pgm.scaffold_from_db(pool, mode=pgm.enums.ScaffoldMode.ASSIMILATE)
    print(
        f"bind has strict_pk=False: {'strict_pk=False' in bind_scaf.code} | "
        f"assimilate suggests Bunk: {'class Bunk(pg.Table):' in assim_scaf.code}"
    )
    # => bind has strict_pk=False: True | assimilate suggests Bunk: True


async def plan_and_execute_adoption(pool: pg.Pool) -> None:
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)

    live = await pgm.introspect_schema(pool, schema_name)
    desired = pgm.snapshot_from_tables(
        Assimilated.RoomKind, AssimilatedBunk.Bunk, schema=schema_name
    )
    adoption = pgm.suggest_adoption_map(live, mode=pgm.enums.ScaffoldMode.ASSIMILATE)
    pgm.validate_adoption_map(live, desired, adoption)

    ap = await pgm.plan_adoption(
        pool,
        (Assimilated.RoomKind, AssimilatedBunk.Bunk),
        adoption=adoption,
        version="0001_assimilate",
        name="assimilate_neighbor_hostel",
    )
    phases = pgm.split_plan_phases(ap.plan)
    rendered_sql = pgm.render_phased_sql(ap)
    print(
        f"adoption phases: tx={len(phases.transactional_steps)} "
        f"post_commit={len(phases.post_commit_steps)} "
        f"has_phase_header={'Phase 2' in rendered_sql}"
    )
    # => adoption phases: tx=4 post_commit=1 has_phase_header=False

    # Execute the compiled adoption migration cleanly and prove zero rows were lost!
    mig = pgm.Migration(
        version="0001_assimilate",
        name="assimilate_neighbor_hostel",
        ops=ap.plan.ops,
    )
    applied = await pgm.upgrade_schema(
        pool,
        (mig,),
        tables=(Assimilated.RoomKind, AssimilatedBunk.Bunk),
        allow_breaking=True,
    )
    row = await pool.one(
        pg.select(AssimilatedBunk.Bunk)
        .columns(AssimilatedBunk.Bunk.label, Assimilated.RoomKind.code)
        .join(Assimilated.RoomKind)
    )
    drift = await pgm.check_drift(pool, tables=(Assimilated.RoomKind, AssimilatedBunk.Bunk))
    print(f"applied={[r.version for r in applied]} joined={row} in_sync={drift.in_sync}")
    # => applied=['0001_assimilate'] joined=("Bram's Top Bunk", 'top_bunk') in_sync=True


class LegacyTariff(pg.Table):
    """Brownfield escape hatches for legacy SQL predicates that predate typed Expr[bool]."""

    legacy_tariff_id: pg.Col[int] = pg.pk(default=pg.identity())
    code: pg.Col[str] = pg.col()
    cents: pg.Col[int] = pg.col()
    code_upper: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pgm.legacy_generated(cls.code_upper, "upper(code)"),)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pgm.legacy_check("cents >= 0 AND length(code) > 0"),
            pg.Index(cls.code, where=pgm.legacy_where("cents > 0")),
        )


async def brownfield_escape_hatches_and_rename_impacts(pool: pg.Pool) -> None:
    # 1. Brownfield escape hatches let you adopt existing SQL checks/partials/generated cols
    #    with zero drift until you rewrite them as typed pg.Check / pg.Index(where=...) Exprs.
    await pgm.sync_schema(
        pool,
        (Assimilated.RoomKind, AssimilatedBunk.Bunk, LegacyTariff),
        version="0002_legacy_tariff",
        name="legacy_tariff",
    )
    drift = await pgm.check_drift(
        pool, tables=(Assimilated.RoomKind, AssimilatedBunk.Bunk, LegacyTariff)
    )
    print(f"legacy_* escape hatches in_sync={drift.in_sync}")
    # => legacy_* escape hatches in_sync=True

    # 2. Before renaming a table in AdoptionMap, check downstream views/triggers/routines.
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    live = await pgm.introspect_schema(pool, schema_name)
    extras = await pgm.introspect_catalog_extras(pool, schema_name)
    rename_map = pgm.AdoptionMap(
        tables={
            "legacy_tariff": pgm.TableMapping(
                target="tariff",
                columns={"legacy_tariff_id": "tariff_id"},
            )
        }
    )
    warnings = pgm.detect_rename_impacts(rename_map, live, extras)
    print(f"rename impact warnings={len(warnings)}")
    # => rename impact warnings=0


async def run(pool: pg.Pool) -> None:
    await audit_and_compare_scaffold_modes(pool)
    await plan_and_execute_adoption(pool)
    await brownfield_escape_hatches_and_rename_impacts(pool)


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

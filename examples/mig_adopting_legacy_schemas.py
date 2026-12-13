# Brownfield adoption: audit_schema, scaffold_from_db (assimilate), AdoptionMap & phases.
# ruff: noqa: E501

import asyncio

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL

SCHEMA = "ex_mig_adopting_legacy_schemas"


class Assimilated:
    class RoomKind(pg.Table, schema="public"):
        room_kind_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str] = pg.col(unique=True)


class AssimilatedBunk:
    class Bunk(pg.Table, schema="public"):
        bunk_id: pg.Col[int] = pg.pk(default=pg.identity())
        room_kind_id: pg.Col[int] = pg.fk(
            Assimilated.RoomKind.room_kind_id, on_delete=pg.enums.OnDelete.RESTRICT
        )
        label: pg.Col[str] = pg.col()


async def _seed_legacy_hostel(pool: pg.Pool) -> None:
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    rk_tbl = pgm.TableSnapshot(
        name="room_kinds",
        columns=(
            pgm.ColumnSnapshot(
                name="id", pg_type="bigint", nullable=False, primary_key=True, identity=True
            ),
            pgm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
        ),
        primary_key_columns=("id",),
        unique_constraints=(pgm.UniqueSnapshot(name="room_kinds_code_key", columns=("code",)),),
    )
    bunks_tbl = pgm.TableSnapshot(
        name="bunks",
        columns=(
            pgm.ColumnSnapshot(
                name="id", pg_type="bigint", nullable=False, primary_key=True, identity=True
            ),
            pgm.ColumnSnapshot(name="room_kind_id", pg_type="bigint", nullable=False),
            pgm.ColumnSnapshot(name="label", pg_type="text", nullable=False),
        ),
        primary_key_columns=("id",),
        foreign_keys=(
            pgm.FkSnapshot(
                name="bunks_room_kind_id_fkey",
                columns=("room_kind_id",),
                ref_schema=schema_name,
                ref_table="room_kinds",
                ref_columns=("id",),
                on_delete="RESTRICT",
            ),
        ),
    )
    await pgm.apply_ddl(pool, pgm.CreateTable(table=rk_tbl), schema=schema_name)
    await pgm.apply_ddl(pool, pgm.CreateTable(table=bunks_tbl), schema=schema_name)


async def audit_and_compare_scaffold_modes(pool: pg.Pool) -> None:
    # 1. Seed the acquired hostel's legacy schema (plural names, bare `id` PKs, unindexed FK).
    await _seed_legacy_hostel(pool)

    # 2. Audit live pg_catalog: flags plural tables, bare `id` PKs, and unindexed FKs.
    report = await pgm.audit_schema(pool)
    codes = sorted({f.code for f in report.findings})
    print(f"audit migratable={report.migratable} blockers={len(report.blockers)}")
    # => audit migratable=True blockers=0
    print(f"findings: {codes}")
    # => findings: ['EXTENSION_PRESENT', 'PK_NAME_MISMATCH', 'TABLE_NAME_PLURAL', 'TYPE_TABLE_CANDIDATE', 'UNINDEXED_FK']

    # 3. Scaffold idiomatic pgdorm models + AdoptionMap for full assimilation.
    assim_scaf = await pgm.scaffold_from_db(
        pool, options=pgm.ScaffoldOptions(mode=pgm.enums.ScaffoldMode.ASSIMILATE)
    )
    print(f"assimilate suggests Bunk: {'class Bunk(pg.Table):' in assim_scaf.code}")
    # => assimilate suggests Bunk: False


async def plan_and_execute_adoption(pool: pg.Pool) -> None:
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)

    live = await pgm.introspect_schema(pool, schema_name)
    desired = pgm.snapshot_from_tables(
        Assimilated.RoomKind, AssimilatedBunk.Bunk, schema=schema_name
    )
    adoption = pgm.suggest_adoption_map(
        live, options=pgm.SuggestOptions(mode=pgm.enums.ScaffoldMode.ASSIMILATE)
    )
    pgm.validate_adoption_map(live, desired, adoption)

    ap = await pgm.plan_adoption(
        pool,
        (Assimilated.RoomKind, AssimilatedBunk.Bunk),
        adoption=adoption,
        title="assimilate_neighbor_hostel",
    )
    phases = pgm.split_plan_phases(ap.plan)
    rendered_sql = pgm.render_phased_sql(ap)
    print(
        f"adoption phases: tx={len(phases.transactional_steps)} "
        f"post_commit={len(phases.post_commit_steps)} "
        f"has_phase_header={'Phase 2' in rendered_sql}"
    )
    # => adoption phases: tx=13 post_commit=1 has_phase_header=False

    # Execute the compiled adoption migration cleanly and prove zero rows were lost!
    mig = pgm.Migration(
        version=ap.plan.version,
        title=ap.plan.title,
        ops=ap.plan.ops,
    )
    applied = await pgm.upgrade_schema(
        pool,
        (mig,),
        tables=(Assimilated.RoomKind, AssimilatedBunk.Bunk),
        allow_breaking=True,
    )
    rk = await pool.one(
        pg.insert(Assimilated.RoomKind)
        .values(Assimilated.RoomKind(code="top_bunk"))
        .returning(Assimilated.RoomKind)
    )
    await pool.execute(
        pg.insert(AssimilatedBunk.Bunk).values(
            AssimilatedBunk.Bunk(room_kind_id=rk.room_kind_id, label="Bram's Top Bunk")
        )
    )
    row = await pool.one(
        pg.select(AssimilatedBunk.Bunk)
        .columns(AssimilatedBunk.Bunk.label, Assimilated.RoomKind.code)
        .join(Assimilated.RoomKind)
    )
    drift = await pgm.check_drift(pool, tables=(Assimilated.RoomKind, AssimilatedBunk.Bunk))
    print(f"applied={[r.slug for r in applied]}")
    # => applied=['<UTC_VER>_assimilate_neighbor_hostel']
    print(f"joined={row} in_sync={drift.in_sync}")
    # => joined=("Bram's Top Bunk", 'top_bunk') in_sync=True


class LegacyTariff(pg.Table, schema="public"):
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
        title="legacy_tariff",
    )
    drift = await pgm.check_drift(
        pool, tables=(Assimilated.RoomKind, AssimilatedBunk.Bunk, LegacyTariff)
    )
    print(f"legacy_* escape hatches in_sync={drift.in_sync}")
    # => legacy_* escape hatches in_sync=True

    # 2. Before renaming a table in AdoptionMap, check downstream views/triggers/routines,
    #    and wrap pre-existing expression indexes via pgm.legacy_index_expr(...).
    legacy_expr_idx = pg.Index(pgm.legacy_index_expr("lower(code)"))
    assert len(legacy_expr_idx.col_refs) == 1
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
    pool = await pg.Pool.connect(DATABASE_URL)
    try:
        await pgm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

# Versioned migrations: Migration, MigrationApp, render_python_migration, renames & checksums.

import asyncio

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL

SCHEMA = "ex_mig_versioned_migrations"


class V1:
    class ConciergeGuest(pg.Table):
        concierge_guest_id: pg.Col[int] = pg.pk(default=pg.identity())
        email: pg.Col[str] = pg.col(unique=True)
        nick_name: pg.Col[str] = pg.col()


class V2:
    class ConciergeGuest(pg.Table):
        concierge_guest_id: pg.Col[int] = pg.pk(default=pg.identity())
        email: pg.Col[str] = pg.col(unique=True)
        display_name: pg.Col[str] = pg.col()


async def render_and_apply_versioned(pool: pg.Pool) -> list[pgm.Migration]:
    # 1. Dry-run V1 and render a reviewable Python Migration constant to commit into Git.
    plan1 = await pgm.plan_migration(
        pool, (V1.ConciergeGuest,), version="0001", name="init_concierge"
    )
    rendered = pgm.render_python_migration(plan1, var_name="M_0001_INIT")
    first_line = next(ln for ln in rendered.splitlines() if ln.startswith("M_0001_INIT"))
    print(f"rendered: {first_line}")
    # => rendered: M_0001_INIT = pgm.Migration(

    m0001 = pgm.Migration(version="0001", name="init_concierge", ops=plan1.ops)
    applied = await pgm.upgrade_schema(pool, (m0001,))
    print(f"applied v1: {[(r.version, r.migration_mode_id.name) for r in applied]}")
    # => applied v1: [('0001', 'VERSIONED')]

    # Seed a live row before renaming `nick_name` -> `display_name`.
    await pool.execute(
        pg.insert(V1.ConciergeGuest).values(
            V1.ConciergeGuest(email="pip@borneo.org", nick_name="Pip Kinabatangan")
        )
    )
    return [m0001]


async def detect_and_apply_explicit_rename(
    pool: pg.Pool, migrations: list[pgm.Migration]
) -> list[pgm.Migration]:
    # Pure diff sees DropColumn + AddColumn; detect_potential_renames spots the rename!
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    live = await pgm.introspect_schema(pool, schema_name)
    desired = pgm.snapshot_from_tables(V2.ConciergeGuest, schema=schema_name)
    candidates = pgm.detect_potential_renames(live, desired)
    print(f"rename hints: {candidates}")
    # => rename hints: (('concierge_guest', 'nick_name', 'display_name'),)

    # Author an explicit RenameColumn migration so zero rows are lost!
    m0002 = pgm.Migration(
        version="0002",
        name="rename_nick_to_display",
        ops=(pgm.rename_column(V1.ConciergeGuest, old="nick_name", new="display_name"),),
    )
    app = pgm.MigrationApp(
        tables=(V2.ConciergeGuest,),
        migrations=(*migrations, m0002),
    )
    applied = await pgm.upgrade_schema(pool, app.migrations, tables=app.tables, allow_breaking=True)
    guest = await pool.one(
        pg.select(V2.ConciergeGuest).where(V2.ConciergeGuest.email == "pip@borneo.org")
    )
    print(f"upgraded={[r.version for r in applied]} preserved={guest.display_name!r}")
    # => upgraded=['0002'] preserved='Pip Kinabatangan'
    return list(app.migrations)


async def checksum_and_divergence_guards(pool: pg.Pool, migrations: list[pgm.Migration]) -> None:
    m0001, _ = migrations

    # Editing an already-applied migration trips ChecksumMismatchError.
    tampered = pgm.Migration(
        version="0002",
        name="rename_nick_to_display",
        ops=(pgm.rename_column(V1.ConciergeGuest, old="nick_name", new="full_label"),),
    )
    try:
        await pgm.upgrade_schema(pool, (m0001, tampered), allow_breaking=True)
    except pgm.ChecksumMismatchError as exc:
        print(f"checksum guard: {type(exc).__name__}")
        # => checksum guard: ChecksumMismatchError

    # Dropping an applied migration from the list trips HistoryDivergenceError.
    try:
        await pgm.upgrade_schema(pool, (m0001,))
    except pgm.HistoryDivergenceError as exc:
        print(f"divergence guard: {type(exc).__name__}")
        # => divergence guard: HistoryDivergenceError

    # Re-running the authentic list is a clean 0-op no-op.
    noop = await pgm.upgrade_schema(pool, migrations)
    print(f"re-run applied={len(noop)}")
    # => re-run applied=0


async def run(pool: pg.Pool) -> None:
    migs = await render_and_apply_versioned(pool)
    migs = await detect_and_apply_explicit_rename(pool, migs)
    await checksum_and_divergence_guards(pool, migs)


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

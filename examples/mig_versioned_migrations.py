# Versioned migrations: Migration, Python files, explicit renames, chain checks & checksum guards.

import asyncio
import tempfile
from datetime import date, datetime
from pathlib import Path
from uuid import UUID

import pgdorm as pg
import pgdorm.migrate as pgm
from _variants import replace_tables
from schema import (
    DATABASE_URL,
    Country,
    Email,
    Guest,
    LoyaltyTier,
    LoyaltyTierType,
    Species,
    SpeciesType,
)

SCHEMA = "ex_mig_versioned_migrations"

BASE_TABLES: tuple[pg.AnyTable, ...] = (SpeciesType, LoyaltyTierType, Guest)


class RenamedPhone:
    class Guest(
        pg.Table, schema="desk", comment="Registered elephant guests across all dormitories."
    ):
        guest_id: pg.Col[int] = pg.pk()
        public_id: pg.Col[UUID] = pg.public_id()
        email: pg.Col[Email] = pg.col(
            unique=True, comment="Primary contact email for booking confirmations."
        )
        first_name: pg.Col[str]
        last_name: pg.Col[str]
        full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species_type_id: pg.Col[Species] = pg.col(default=Species.SAVANNA)
        contact_phone: pg.Col[str | None] = pg.col(default=None)
        country: pg.Col[Country | None] = pg.col(default=None)
        birth_date: pg.Col[date | None] = pg.col(default=None)
        loyalty_tier_type_id: pg.Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
        peanut_points: pg.Col[int] = pg.col(default=0)
        reinforced_floor: pg.Col[bool] = pg.col(default=False)
        extra_peanuts: pg.Col[bool] = pg.col(default=False)
        mud_bath_access: pg.Col[bool] = pg.col(default=False)
        pillow: pg.Col[str | None] = pg.col(default=None)
        marketing_opt_in: pg.Col[bool] = pg.col(default=False)
        created_at: pg.Col[datetime] = pg.created_at()

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.last_name, cls.guest_id),
                pg.Index(
                    pg.func("lower", cls.last_name),
                    using=pg.enums.IndexMethod.GIN,
                    opclass="gin_trgm_ops",
                ),
            )


RENAMED_TABLES = replace_tables(BASE_TABLES, RenamedPhone.Guest)


async def render_and_apply_versioned(pool: pg.Pool) -> list[pgm.Migration]:
    # 1. Dry-run the initial schema and render a reviewable Python Migration constant for Git.
    plan1 = await pgm.plan_migration(pool, BASE_TABLES, title="init_guests")
    rendered = pgm.render_python_migration(plan1, var_name="M_INIT_GUESTS")
    first_line = next(ln for ln in rendered.splitlines() if ln.startswith("M_INIT_GUESTS"))
    print(f"rendered: {first_line}")
    # => rendered: M_INIT_GUESTS = pgm.Migration(

    m_init = pgm.Migration(version=plan1.version, title=plan1.title, ops=plan1.ops)
    applied = await pgm.upgrade_schema(
        pool, (m_init,), schema="desk", policy=pgm.MigrationPolicy(schemas=("core", "desk"))
    )
    print(f"applied init: {[(r.slug, r.migration_mode_type_id.name) for r in applied]}")
    # => applied init: [('<UTC_VER>_init_guests', 'VERSIONED')]

    # Seed a live Guest row before renaming `phone` -> `contact_phone`.
    await pool.execute(
        pg.insert(Guest).values(
            Guest(
                email="pip@borneo.org",
                first_name="Pip",
                last_name="Kinabatangan",
                species_type_id=Species.PYGMY,
                phone="+60-89-555-010",
            )
        )
    )
    return [m_init]


async def detect_and_apply_explicit_rename(
    pool: pg.Pool, migrations: list[pgm.Migration]
) -> list[pgm.Migration]:
    # Pure diff sees DropColumn + AddColumn; detect_potential_renames spots the rename!
    live = await pgm.introspect_schema(pool, "desk")
    desired = pgm.snapshot_from_tables(RenamedPhone.Guest, schema="desk")
    candidates = pgm.detect_potential_renames(live, desired)
    assert len(candidates) > 0
    print(f"rename hints: {candidates}")
    # => rename hints: (('guest', 'phone', 'contact_phone'),)

    # Author an explicit RenameColumn migration so zero rows are lost!
    m_rename = pgm.Migration(
        version=pgm.new_migration_version(),
        title="rename_phone_to_contact_phone",
        ops=(pgm.RenameColumn(table="guest", old_name="phone", new_name="contact_phone"),),
    )
    app = pgm.MigrationApp(
        pg.Registry(*RENAMED_TABLES),
        migrations=(*migrations, m_rename),
    )
    applied = await pgm.upgrade_schema(
        pool,
        app.migrations,
        tables=app.tables,
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=app.schemas, allow_breaking=True),
    )
    guest = await pool.one(
        pg.select(RenamedPhone.Guest).where(RenamedPhone.Guest.email == "pip@borneo.org")
    )
    print(f"upgraded={[r.slug for r in applied]} preserved={guest.contact_phone!r}")
    # => upgraded=['<UTC_VER>_rename_phone_to_contact_phone'] preserved='+60-89-555-010'
    return list(app.migrations)


async def checksum_and_divergence_guards(pool: pg.Pool, migrations: list[pgm.Migration]) -> None:
    m_init, m_rename = migrations

    # Editing an already-applied migration trips ChecksumMismatchError.
    tampered = pgm.Migration(
        version=m_rename.version,
        title=m_rename.title,
        ops=(pgm.RenameColumn(table="guest", old_name="phone", new_name="primary_phone"),),
    )
    try:
        await pgm.upgrade_schema(
            pool,
            (m_init, tampered),
            schema="desk",
            policy=pgm.MigrationPolicy(schemas=("core", "desk"), allow_breaking=True),
        )
    except pgm.ChecksumMismatchError as exc:
        print(f"checksum guard: {type(exc).__name__}")
        # => checksum guard: ChecksumMismatchError

    # Dropping an applied migration from the list trips HistoryDivergenceError.
    try:
        await pgm.upgrade_schema(
            pool, (m_init,), schema="desk", policy=pgm.MigrationPolicy(schemas=("core", "desk"))
        )
    except pgm.HistoryDivergenceError as exc:
        print(f"divergence guard: {type(exc).__name__}")
        # => divergence guard: HistoryDivergenceError

    # Re-running the authentic list is a clean 0-op no-op.
    noop = await pgm.upgrade_schema(
        pool, migrations, schema="desk", policy=pgm.MigrationPolicy(schemas=("core", "desk"))
    )
    print(f"re-run applied={len(noop)}")
    # => re-run applied=0


def python_migration_files_and_chain_verification(migrations: list[pgm.Migration]) -> None:
    # Render versioned Python migration files, discover them from disk, and verify chain order.
    m_init, m_rename = migrations
    p_init = pgm.compile_plan(m_init.ops, schema="desk", version=m_init.version, title=m_init.title)
    p_rename = pgm.compile_plan(
        m_rename.ops, schema="desk", version=m_rename.version, title=m_rename.title
    )
    with tempfile.TemporaryDirectory() as tmp_dir:
        migs_dir = Path(tmp_dir)
        (migs_dir / f"{p_init.slug}.py").write_text(
            pgm.render_python_migration(p_init, var_name="MIGRATION"), encoding="utf-8"
        )
        (migs_dir / f"{p_rename.slug}.py").write_text(
            pgm.render_python_migration(p_rename, var_name="MIGRATION"), encoding="utf-8"
        )
        discovered = pgm.discover_migrations(migs_dir)
        pgm.verify_migration_chain(discovered)

    # Typed RLS and comment ops compile directly from Python Table + Expr[bool] with zero raw SQL.
    rls_plan = pgm.compile_plan(
        (
            pgm.EnableRls(table=RenamedPhone.Guest, force=True),
            pgm.CreatePolicy(table=RenamedPhone.Guest, name="p_tenant", using=pg.lit(True)),
        ),
        schema="desk",
    )
    comment_plan = pgm.compile_plan(
        (
            pgm.SetComment(
                table=RenamedPhone.Guest,
                column=RenamedPhone.Guest.contact_phone,
                comment="Primary guest contact phone",
            ),
        ),
        schema="desk",
    )
    assert any(s.sql and "COMMENT ON COLUMN" in s.sql for s in comment_plan.steps)
    print(f"python files={len(discovered)} rls_steps={[s.op_kind for s in rls_plan.steps]}")
    # => python files=2 rls_steps=['enable_rls', 'enable_rls', 'create_policy']


async def run(pool: pg.Pool) -> None:
    migs = await render_and_apply_versioned(pool)
    migs = await detect_and_apply_explicit_rename(pool, migs)
    await checksum_and_divergence_guards(pool, migs)
    python_migration_files_and_chain_verification(migs)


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

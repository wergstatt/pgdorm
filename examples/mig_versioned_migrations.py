# Versioned migrations: Migration, JSON manifests, automatic rollbacks, renames & checksums.

import asyncio
import json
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
    StayPreferences,
    immutable_unaccent,
)

SCHEMA = "ex_mig_versioned_migrations"

BASE_TABLES: tuple[pg.AnyTable, ...] = (SpeciesType, LoyaltyTierType, Guest)


class RenamedPhone:
    class Guest(pg.Table, schema="desk"):
        guest_id: pg.Col[int] = pg.pk(default=pg.identity())
        public_id: pg.Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
        email: pg.Col[Email] = pg.col(unique=True)
        first_name: pg.Col[str]
        last_name: pg.Col[str]
        full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species_type_id: pg.Col[Species] = pg.col(default=Species.SAVANNA)
        contact_phone: pg.Col[str | None] = pg.col(default=None)
        country: pg.Col[Country | None] = pg.col(default=None)
        birth_date: pg.Col[date | None] = pg.col(default=None)
        loyalty_tier_type_id: pg.Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
        peanut_points: pg.Col[int] = pg.col(default=0)
        preferences: pg.Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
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
                    immutable_unaccent(cls.last_name),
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
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    live = await pgm.introspect_schema(pool, schema_name)
    desired = pgm.snapshot_from_tables(*RENAMED_TABLES, schema=schema_name)
    candidates = pgm.detect_potential_renames(live, desired)
    print(f"rename hints: {candidates}")
    # => rename hints: ()

    # Author an explicit RenameColumn migration so zero rows are lost!
    m_rename = pgm.Migration(
        version=pgm.new_migration_version(),
        title="rename_phone_to_contact_phone",
        ops=(pgm.RenameColumn(table="guest", old_name="phone", new_name="contact_phone"),),
    )
    app = pgm.MigrationApp(
        schemas=("core", "desk"),
        tables=RENAMED_TABLES,
        migrations=(*migrations, m_rename),
    )
    applied = await pgm.upgrade_schema(
        pool,
        app.migrations,
        tables=app.tables,
        allow_breaking=True,
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=app.schemas),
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
            allow_breaking=True,
            schema="desk",
            policy=pgm.MigrationPolicy(schemas=("core", "desk")),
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


async def tamper_sealed_json_manifests(migrations: list[pgm.Migration]) -> None:
    # Serialize tamper-sealed <slug>.json manifests, verify chain continuity, and reverse RLS ops.
    m_init, m_rename = migrations
    payload = m_rename.to_dict()
    assert payload["schema_version"] == pgm.MIGRATION_JSON_SCHEMA_VERSION
    assert pgm.Migration.from_dict(payload) == m_rename
    raw_json = m_rename.to_json()
    assert pgm.Migration.from_json(raw_json).checksum == m_rename.checksum

    tampered_payload = json.loads(raw_json)
    tampered_payload["title"] = "tampered_but_check_ops"
    tampered_payload["ops"][0]["new_name"] = "hijacked_phone"
    try:
        pgm.Migration.from_json(json.dumps(tampered_payload))
    except pgm.ChecksumMismatchError as exc:
        print(f"json tamper guard: {type(exc).__name__}")
        # => json tamper guard: ChecksumMismatchError

    p_init = pgm.compile_plan(m_init.ops, schema="desk", version=m_init.version, title=m_init.title)
    p_rename = pgm.compile_plan(
        m_rename.ops, schema="desk", version=m_rename.version, title=m_rename.title
    )
    with tempfile.TemporaryDirectory() as tmp_dir:
        migs_dir = Path(tmp_dir)
        (migs_dir / f"{p_init.slug}.json").write_text(
            pgm.render_migration_json(p_init), encoding="utf-8"
        )
        (migs_dir / f"{p_rename.slug}.json").write_text(
            pgm.render_migration_json(p_rename), encoding="utf-8"
        )
        discovered = pgm.discover_migrations(migs_dir)
        pgm.verify_migration_chain(discovered)

    sec_mig = pgm.Migration(
        version=pgm.new_migration_version(),
        title="lock_down_guest",
        ops=(
            pgm.EnableRls(table="guest", force=True),
            pgm.CreatePolicy(table="guest", name="p_tenant", using_sql="true"),
            pgm.GrantSchema(schema="desk", role="app_reader"),
        ),
    )
    sec_rev = pgm.reverse_migration(
        sec_mig, pgm.snapshot_from_tables(*RENAMED_TABLES, schema="desk")
    )
    assert isinstance(sec_rev.ops[0], pgm.RevokeSchema)
    assert isinstance(sec_rev.ops[1], pgm.DropPolicy)
    assert isinstance(sec_rev.ops[2], pgm.DisableRls)
    rehydrated = pgm.op_from_dict({"op": "revoke_schema", "schema": "desk", "role": "app_reader"})
    assert rehydrated == pgm.RevokeSchema(schema="desk", role="app_reader")
    print(
        f"json manifests={len(discovered)} v={pgm.MIGRATION_JSON_SCHEMA_VERSION} "
        f"rev={[op.op_kind for op in sec_rev.ops]}"
    )
    # => json manifests=2 v=1 rev=['revoke_schema', 'drop_policy', 'disable_rls']


async def automatic_ledger_rollback(pool: pg.Pool, migrations: list[pgm.Migration]) -> None:
    # Preview and execute an atomic ledger-backed rollback, guard irreversible ops, then re-apply.
    rb_plans: list[pgm.RollbackStepPlan] = await pgm.plan_rollback(
        pool, steps=1, schema="desk", migrations=migrations
    )
    assert len(rb_plans) == 1
    assert rb_plans[0].plan.ops[0].op_kind == "rename_column"

    one_way = pgm.Migration(
        version=pgm.new_migration_version(),
        title="drop_old_policy",
        ops=(pgm.DropPolicy(table="guest", name="p_legacy"),),
    )
    try:
        pgm.reverse_migration(one_way, pgm.snapshot_from_tables(*RENAMED_TABLES, schema="desk"))
    except pgm.IrreversibleMigrationError as exc:
        print(f"irreversible guard: {type(exc).__name__}")
        # => irreversible guard: IrreversibleMigrationError

    rolled = await pgm.rollback_schema(
        pool,
        steps=1,
        schema="desk",
        migrations=migrations,
        allow_breaking=True,
        options=pgm.RollbackOptions(schemas=("core", "desk")),
    )
    guest_before = await pool.one(pg.select(Guest).where(Guest.email == "pip@borneo.org"))
    assert rolled[0].migration_status_type_id is pgm.MigrationStatus.ROLLED_BACK
    reapplied = await pgm.upgrade_schema(
        pool,
        migrations,
        tables=RENAMED_TABLES,
        allow_breaking=True,
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=("core", "desk")),
    )
    roundtrip_app = pgm.MigrationApp(
        schema="desk",
        schemas=("core", "desk"),
        tables=RENAMED_TABLES,
        migrations=tuple(migrations),
    )
    await pgm.assert_migration_roundtrip(pool, roundtrip_app)
    print(
        f"rolled_back={rolled[0].migration_status_type_id.name} "
        f"restored_phone={guest_before.phone!r} reapplied={len(reapplied)}"
    )
    # => rolled_back=ROLLED_BACK restored_phone='+60-89-555-010' reapplied=1


async def run(pool: pg.Pool) -> None:
    migs = await render_and_apply_versioned(pool)
    migs = await detect_and_apply_explicit_rename(pool, migs)
    await checksum_and_divergence_guards(pool, migs)
    await tamper_sealed_json_manifests(migs)
    await automatic_ledger_rollback(pool, migs)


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

# Versioned migrations: offline replay, historical_table backfills, CreatePolicy & checksum guards.

import asyncio
import tempfile
from pathlib import Path

import pgdorm as pgd
import pgdorm.migrate as pgdm
from schema import (
    DATABASE_URL,
    Guest,
    LoyaltyTierType,
    Species,
    SpeciesType,
)

SCHEMA = "ex_mig_versioned_migrations"

BASE_TABLES: tuple[pgd.AnyTable, ...] = (SpeciesType, LoyaltyTierType, Guest)


async def render_and_apply_versioned(pool: pgd.Pool) -> list[pgdm.Migration]:
    # 1. Plan the initial migration offline from a single models.py Registry (zero DB needed)
    #    and render a reviewable Python Migration constant for Git.
    app = pgdm.MigrationApp(pgd.Registry(*BASE_TABLES))
    plan1 = app.plan_offline(from_empty=True, title="init_guests")
    rendered = pgdm.render_python_migration(plan1, var_name="M_INIT_GUESTS")
    first_line = next(ln for ln in rendered.splitlines() if ln.startswith("M_INIT_GUESTS"))
    print(f"rendered: {first_line}")
    # => rendered: M_INIT_GUESTS = pgdm.Migration(

    m_init = pgdm.Migration(version=plan1.version, title=plan1.title, ops=plan1.ops)
    applied = await pgdm.upgrade_schema(
        pool, (m_init,), schema="desk", policy=pgdm.MigrationPolicy(schemas=("core", "desk"))
    )
    print(f"applied init: {[(r.slug, r.migration_mode_type_id.name) for r in applied]}")
    # => applied init: [('<UTC_VER>_init_guests', 'VERSIONED')]

    # Seed a live Guest row before renaming `phone` -> `contact_phone` and backfilling badges.
    await pool.execute(
        pgd.insert(Guest).values(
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


async def offline_replay_rename_and_backfill(
    pool: pgd.Pool, migrations: list[pgdm.Migration]
) -> list[pgdm.Migration]:
    # 2. Author an explicit RenameColumn + additive badge_code + RLS policy migration.
    m_init = migrations[0]
    m_rename = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="rename_phone_and_add_badge",
        ops=(
            pgdm.RenameColumn(table="guest", old_name="phone", new_name="contact_phone"),
            pgdm.AddColumn(
                table="guest",
                column=pgdm.ColumnSnapshot(name="badge_code", pg_type="TEXT", nullable=True),
            ),
            pgdm.EnableRls(table="desk.guest", force=True),
            pgdm.CreatePolicy(
                table="desk.guest",
                name="p_guest_tenant",
                using=pgd.lit(True),
            ),
        ),
    )

    # Replay committed migrations offline (the engine behind `pgdorm migration render --offline`)
    # so rename detection and historical backfill tables need zero duplicated model wrappers.
    before_snap = pgdm.replay_migrations_to_snapshot(
        (m_init,), schema="desk", schemas=("core", "desk")
    )
    after_snap = pgdm.replay_migrations_to_snapshot(
        (m_init, m_rename), schema="desk", schemas=("core", "desk")
    )
    candidates = pgdm.detect_potential_renames(before_snap, after_snap)
    assert len(candidates) > 0
    print(f"offline replay rename hints: {candidates}")
    # => offline replay rename hints: (('desk.guest', 'phone', 'contact_phone'),)

    # Build a frozen historical Table from the replayed snapshot for RunPython backfills —
    # immune to any future column renames or drops in live models.py.
    hist = pgdm.SnapshotTables.from_migrations(
        (m_init, m_rename), schema="desk", schemas=("core", "desk")
    )
    guest_at_m2 = pgdm.historical_table(after_snap, "guest", schema="desk")
    assert guest_at_m2.__pg_table__ == hist.table("guest", schema="desk").__pg_table__

    async def backfill_badge_codes(tx: pgd.Transaction) -> None:
        first_col = hist.col("guest", "first_name", schema="desk")
        phone_col = hist.col("guest", "contact_phone", schema="desk")
        badge_expr = (
            pgd.func("upper", first_col, returns=str)
            .concat("-")
            .concat(
                pgd.func(
                    "right",
                    pgd.fn.coalesce(phone_col, "000"),
                    pgd.lit(3, pg_type=pgd.types.Int4),
                    returns=str,
                )
            )
        )
        await tx.execute(
            pgd.update(guest_at_m2)
            .set(badge_code=badge_expr)
            .where(hist.col("guest", "badge_code", schema="desk").is_null())
        )

    m_backfill = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="backfill_guest_badges",
        ops=(pgdm.RunPython(name="backfill_badge_codes", fn=backfill_badge_codes),),
    )

    chain = [m_init, m_rename, m_backfill]
    applied = await pgdm.upgrade_schema(
        pool,
        chain,
        schema="desk",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk"), allow_breaking=True),
    )
    contact_phone, badge_code = await pool.one(
        pgd.select(guest_at_m2)
        .columns(
            hist.col("guest", "contact_phone", schema="desk"),
            hist.col("guest", "badge_code", schema="desk"),
        )
        .where(hist.col("guest", "email", schema="desk") == "pip@borneo.org")
    )
    print(f"upgraded={[r.slug for r in applied]}")
    # => upgraded=['<UTC_VER>_rename_phone_and_add_badge', '<UTC_VER>_backfill_guest_badges']
    print(f"preserved={contact_phone!r} badge={badge_code!r}")
    # => preserved='+60-89-555-010' badge='PIP-010'
    return chain


async def checksum_and_divergence_guards(pool: pgd.Pool, migrations: list[pgdm.Migration]) -> None:
    m_init, m_rename, m_backfill = migrations

    # Editing an already-applied migration trips ChecksumMismatchError.
    tampered = pgdm.Migration(
        version=m_rename.version,
        title=m_rename.title,
        ops=(pgdm.RenameColumn(table="guest", old_name="phone", new_name="primary_phone"),),
    )
    try:
        await pgdm.upgrade_schema(
            pool,
            (m_init, tampered, m_backfill),
            schema="desk",
            policy=pgdm.MigrationPolicy(schemas=("core", "desk"), allow_breaking=True),
        )
    except pgdm.ChecksumMismatchError as exc:
        print(f"checksum guard: {type(exc).__name__}")
        # => checksum guard: ChecksumMismatchError

    # Dropping an applied migration from the list trips HistoryDivergenceError.
    try:
        await pgdm.upgrade_schema(
            pool, (m_init,), schema="desk", policy=pgdm.MigrationPolicy(schemas=("core", "desk"))
        )
    except pgdm.HistoryDivergenceError as exc:
        print(f"divergence guard: {type(exc).__name__}")
        # => divergence guard: HistoryDivergenceError

    # Re-running the authentic list is a clean 0-op no-op.
    noop = await pgdm.upgrade_schema(
        pool, migrations, schema="desk", policy=pgdm.MigrationPolicy(schemas=("core", "desk"))
    )
    print(f"re-run applied={len(noop)}")
    # => re-run applied=0


def python_migration_files_and_chain_verification(migrations: list[pgdm.Migration]) -> None:
    # Render pure-DDL Python migration files (including CreatePolicy), discover from disk,
    # and verify linear chain order.
    m_init, m_rename = migrations[0], migrations[1]
    p_init = pgdm.compile_plan(
        m_init.ops, schema="desk", version=m_init.version, title=m_init.title
    )
    p_rename = pgdm.compile_plan(
        m_rename.ops, schema="desk", version=m_rename.version, title=m_rename.title
    )
    rendered_rename = pgdm.render_python_migration(p_rename, var_name="MIGRATION")
    assert "pgdm.CreatePolicy(" in rendered_rename
    with tempfile.TemporaryDirectory() as tmp_dir:
        migs_dir = Path(tmp_dir)
        (migs_dir / f"{p_init.slug}.py").write_text(
            pgdm.render_python_migration(p_init, var_name="MIGRATION"), encoding="utf-8"
        )
        (migs_dir / f"{p_rename.slug}.py").write_text(rendered_rename, encoding="utf-8")
        discovered = pgdm.discover_migrations(migs_dir)
        pgdm.verify_migration_chain(discovered)

    # Self-contained comment ops compile cleanly from literal table/column identifiers.
    comment_plan = pgdm.compile_plan(
        (
            pgdm.SetComment(
                table="desk.guest",
                column="contact_phone",
                comment="Primary guest contact phone",
            ),
        ),
        schema="desk",
    )
    assert any(s.sql and "COMMENT ON COLUMN" in s.sql for s in comment_plan.steps)
    policy_steps = [
        s.op_kind for s in p_rename.steps if "rls" in s.op_kind or "policy" in s.op_kind
    ]
    print(f"python files={len(discovered)} rls_steps={policy_steps}")
    # => python files=2 rls_steps=['enable_rls', 'force_rls', 'create_policy']


async def run(pool: pgd.Pool) -> None:
    migs = await render_and_apply_versioned(pool)
    migs = await offline_replay_rename_and_backfill(pool, migs)
    await checksum_and_divergence_guards(pool, migs)
    python_migration_files_and_chain_verification(migs)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgdm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

# Versioned migrations: offline replay, historical_table backfills, CreatePolicy & checksum guards.

import asyncio
import tempfile
from pathlib import Path

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import (
    DATABASE_URL,
    Guest,
    LoyaltyTierType,
    Species,
    SpeciesType,
)

SCHEMA = "ex_mig_versioned_migrations"

BASE_TABLES: tuple[pg.AnyTable, ...] = (SpeciesType, LoyaltyTierType, Guest)


async def render_and_apply_versioned(pool: pg.Pool) -> list[pgm.Migration]:
    # 1. Plan the initial migration offline from a single models.py Registry (zero DB needed)
    #    and render a reviewable Python Migration constant for Git.
    app = pgm.MigrationApp(pg.Registry(*BASE_TABLES))
    plan1 = app.plan_offline(from_empty=True, title="init_guests")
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

    # Seed a live Guest row before renaming `phone` -> `contact_phone` and backfilling badges.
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


async def offline_replay_rename_and_backfill(
    pool: pg.Pool, migrations: list[pgm.Migration]
) -> list[pgm.Migration]:
    # 2. Author an explicit RenameColumn + additive badge_code + RLS policy migration.
    m_init = migrations[0]
    m_rename = pgm.Migration(
        version=pgm.new_migration_version(),
        title="rename_phone_and_add_badge",
        ops=(
            pgm.RenameColumn(table="guest", old_name="phone", new_name="contact_phone"),
            pgm.AddColumn(
                table="guest",
                column=pgm.ColumnSnapshot(name="badge_code", pg_type="TEXT", nullable=True),
            ),
            pgm.EnableRls(table="desk.guest", force=True),
            pgm.CreatePolicy(
                table="desk.guest",
                name="p_guest_tenant",
                using=pg.lit(True),
            ),
        ),
    )

    # Replay committed migrations offline (the engine behind `pgdorm migration render --offline`)
    # so rename detection and historical backfill tables need zero duplicated model wrappers.
    before_snap = pgm.replay_migrations_to_snapshot(
        (m_init,), schema="desk", schemas=("core", "desk")
    )
    after_snap = pgm.replay_migrations_to_snapshot(
        (m_init, m_rename), schema="desk", schemas=("core", "desk")
    )
    candidates = pgm.detect_potential_renames(before_snap, after_snap)
    assert len(candidates) > 0
    print(f"offline replay rename hints: {candidates}")
    # => offline replay rename hints: (('desk.guest', 'phone', 'contact_phone'),)

    # Build a frozen historical Table from the replayed snapshot for RunPython backfills —
    # immune to any future column renames or drops in live models.py.
    hist = pgm.SnapshotTables.from_migrations(
        (m_init, m_rename), schema="desk", schemas=("core", "desk")
    )
    guest_at_m2 = pgm.historical_table(after_snap, "guest", schema="desk")
    assert guest_at_m2.__pg_table__ == hist.table("guest", schema="desk").__pg_table__

    async def backfill_badge_codes(tx: pg.Transaction) -> None:
        first_col = hist.col("guest", "first_name", schema="desk")
        phone_col = hist.col("guest", "contact_phone", schema="desk")
        badge_expr = (
            pg.func("upper", first_col, returns=str)
            .concat("-")
            .concat(
                pg.func(
                    "right",
                    pg.coalesce(phone_col, "000"),
                    pg.lit(3, pg_type=pg.Int4),
                    returns=str,
                )
            )
        )
        await tx.execute(
            pg.update(guest_at_m2)
            .set(badge_code=badge_expr)
            .where(hist.col("guest", "badge_code", schema="desk").is_null())
        )

    m_backfill = pgm.Migration(
        version=pgm.new_migration_version(),
        title="backfill_guest_badges",
        ops=(pgm.RunPython(name="backfill_badge_codes", fn=backfill_badge_codes),),
    )

    chain = [m_init, m_rename, m_backfill]
    applied = await pgm.upgrade_schema(
        pool,
        chain,
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=("core", "desk"), allow_breaking=True),
    )
    contact_phone, badge_code = await pool.one(
        pg.select(guest_at_m2)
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


async def checksum_and_divergence_guards(pool: pg.Pool, migrations: list[pgm.Migration]) -> None:
    m_init, m_rename, m_backfill = migrations

    # Editing an already-applied migration trips ChecksumMismatchError.
    tampered = pgm.Migration(
        version=m_rename.version,
        title=m_rename.title,
        ops=(pgm.RenameColumn(table="guest", old_name="phone", new_name="primary_phone"),),
    )
    try:
        await pgm.upgrade_schema(
            pool,
            (m_init, tampered, m_backfill),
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
    # Render pure-DDL Python migration files (including CreatePolicy), discover from disk,
    # and verify linear chain order.
    m_init, m_rename = migrations[0], migrations[1]
    p_init = pgm.compile_plan(m_init.ops, schema="desk", version=m_init.version, title=m_init.title)
    p_rename = pgm.compile_plan(
        m_rename.ops, schema="desk", version=m_rename.version, title=m_rename.title
    )
    rendered_rename = pgm.render_python_migration(p_rename, var_name="MIGRATION")
    assert "pgm.CreatePolicy(" in rendered_rename
    with tempfile.TemporaryDirectory() as tmp_dir:
        migs_dir = Path(tmp_dir)
        (migs_dir / f"{p_init.slug}.py").write_text(
            pgm.render_python_migration(p_init, var_name="MIGRATION"), encoding="utf-8"
        )
        (migs_dir / f"{p_rename.slug}.py").write_text(rendered_rename, encoding="utf-8")
        discovered = pgm.discover_migrations(migs_dir)
        pgm.verify_migration_chain(discovered)

    # Self-contained comment ops compile cleanly from literal table/column identifiers.
    comment_plan = pgm.compile_plan(
        (
            pgm.SetComment(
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
    # => python files=2 rls_steps=['enable_rls', 'enable_rls', 'create_policy']


async def run(pool: pg.Pool) -> None:
    migs = await render_and_apply_versioned(pool)
    migs = await offline_replay_rename_and_backfill(pool, migs)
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

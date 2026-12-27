# Zero-downtime Expand -> RunPython Backfill -> Enforce -> Contract on canonical Guest.

import asyncio
from datetime import date, datetime
from uuid import UUID

import pgdorm as pgd
import pgdorm.migrate as pgdm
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

SCHEMA = "ex_mig_backfills_expand_contract"

BASE_TABLES: tuple[pgd.AnyTable, ...] = (SpeciesType, LoyaltyTierType, Guest)


class AfterExpand:
    class Guest(
        pgd.Table, schema="desk", comment="Registered elephant guests across all dormitories."
    ):
        guest_id: pgd.Col[int] = pgd.pk()
        public_id: pgd.Col[UUID] = pgd.public_id()
        email: pgd.Col[Email] = pgd.col(
            unique=True, comment="Primary contact email for booking confirmations."
        )
        first_name: pgd.Col[str]
        last_name: pgd.Col[str]
        full_name: pgd.Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
        species_type_id: pgd.Col[Species] = pgd.col(default=Species.SAVANNA)
        phone: pgd.Col[str | None] = pgd.col(default=None)
        phone_e164: pgd.Col[str | None] = pgd.col(default=None)
        country: pgd.Col[Country | None] = pgd.col(default=None)
        birth_date: pgd.Col[date | None] = pgd.col(default=None)
        loyalty_tier_type_id: pgd.Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
        peanut_points: pgd.Col[int] = pgd.col(default=0)
        reinforced_floor: pgd.Col[bool] = pgd.col(default=False)
        extra_peanuts: pgd.Col[bool] = pgd.col(default=False)
        mud_bath_access: pgd.Col[bool] = pgd.col(default=False)
        pillow: pgd.Col[str | None] = pgd.col(default=None)
        marketing_opt_in: pgd.Col[bool] = pgd.col(default=False)
        created_at: pgd.Col[datetime] = pgd.created_at()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(cls.last_name, cls.guest_id),
                pgd.Index(
                    pgd.Index.col(pgd.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                    using=pgd.enums.IndexMethod.GIN,
                ),
            )


class AfterContract:
    class Guest(
        pgd.Table, schema="desk", comment="Registered elephant guests across all dormitories."
    ):
        guest_id: pgd.Col[int] = pgd.pk()
        public_id: pgd.Col[UUID] = pgd.public_id()
        email: pgd.Col[Email] = pgd.col(
            unique=True, comment="Primary contact email for booking confirmations."
        )
        first_name: pgd.Col[str]
        last_name: pgd.Col[str]
        full_name: pgd.Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
        species_type_id: pgd.Col[Species] = pgd.col(default=Species.SAVANNA)
        phone_e164: pgd.Col[str] = pgd.col(index=True)
        country: pgd.Col[Country | None] = pgd.col(default=None)
        birth_date: pgd.Col[date | None] = pgd.col(default=None)
        loyalty_tier_type_id: pgd.Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
        peanut_points: pgd.Col[int] = pgd.col(default=0)
        reinforced_floor: pgd.Col[bool] = pgd.col(default=False)
        extra_peanuts: pgd.Col[bool] = pgd.col(default=False)
        mud_bath_access: pgd.Col[bool] = pgd.col(default=False)
        pillow: pgd.Col[str | None] = pgd.col(default=None)
        marketing_opt_in: pgd.Col[bool] = pgd.col(default=False)
        created_at: pgd.Col[datetime] = pgd.created_at()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(cls.last_name, cls.guest_id),
                pgd.Index(
                    pgd.Index.col(pgd.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                    using=pgd.enums.IndexMethod.GIN,
                ),
                pgd.Check(pgd.func("length", cls.phone_e164, returns=int) > 0),
            )


FINAL_TABLES = replace_tables(BASE_TABLES, AfterContract.Guest)


async def backfill_phone_e164(tx: pgd.Transaction) -> None:
    # 100% typed pgdorm queries inside RunPython — zero raw SQL strings, idempotent on re-run!
    pending = await tx.all(
        pgd.select(AfterExpand.Guest)
        .where(AfterExpand.Guest.phone_e164.is_null())
        .order_by(AfterExpand.Guest.guest_id.asc())
    )
    for row in pending:
        raw = (row.phone or "").replace(" ", "").replace("-", "")
        normalized = raw if raw.startswith("+") else f"+{raw}"
        await tx.execute(
            pgd.update(AfterExpand.Guest)
            .set(phone_e164=normalized)
            .where(AfterExpand.Guest.guest_id == row.guest_id)
        )


async def expand_backfill_enforce_contract(pool: pgd.Pool) -> None:
    # Stage 1 (Expand) + Stage 2 (Backfill) + Stage 3 (Enforce) — zero breaking/destructive ops!
    phone_idx_name = pgd.index_name(AfterContract.Guest, AfterContract.Guest.phone_e164)
    phone_chk_name = pgd.constraint_name(
        AfterContract.Guest,
        kind=pgd.enums.ConstraintKind.CHECK,
        check=pgd.func("length", AfterContract.Guest.phone_e164, returns=int) > 0,
    )
    m_expand = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_phone_e164_col",
        ops=(
            pgdm.AddColumn(
                table="guest",
                column=pgdm.ColumnSnapshot(name="phone_e164", pg_type="text", nullable=True),
            ),
        ),
    )
    m_backfill = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="backfill_phone_e164",
        ops=(pgdm.RunPython(name="normalize_phone_e164", fn=backfill_phone_e164),),
    )
    m_enforce = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="enforce_phone_e164",
        ops=(
            pgdm.SetNotNull(table="guest", column="phone_e164"),
            pgdm.AddCheck(
                table="guest",
                check=pgdm.CheckSnapshot(
                    name=phone_chk_name,
                    expr_sql="length(phone_e164) > 0",
                ),
            ),
            pgdm.CreateIndex(
                table="guest",
                index=pgdm.IndexSnapshot(
                    name=phone_idx_name,
                    columns=("phone_e164",),
                ),
            ),
            pgdm.AnalyzeTable(table="guest"),
        ),
    )
    applied = await pgdm.upgrade_schema(
        pool,
        (m_expand, m_backfill, m_enforce),
        schema="desk",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk")),
    )
    print(f"stages 1-3 applied: {[r.title for r in applied]}")
    # => stages 1-3 applied: ['add_phone_e164_col', 'backfill_phone_e164', 'enforce_phone_e164']

    # Stage 4 (Contract): drop legacy phone column after all app pods read phone_e164.
    m_contract = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="drop_legacy_phone",
        ops=(pgdm.DropColumn(table="guest", column="phone"),),
    )
    contracted = await pgdm.upgrade_schema(
        pool,
        (m_expand, m_backfill, m_enforce, m_contract),
        tables=FINAL_TABLES,
        schema="desk",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk"), allow_destructive=True),
    )
    rows = await pool.all(
        pgd.select(AfterContract.Guest)
        .columns(AfterContract.Guest.first_name, AfterContract.Guest.phone_e164)
        .order_by(AfterContract.Guest.guest_id.asc())
    )
    print(f"stage 4={[r.slug for r in contracted]}")
    # => stage 4=['<UTC_VER>_drop_legacy_phone']
    print(f"rows={rows}")
    # => rows=[('Jumbo', '+26771555010'), ('Bram', '+35191555020'), ('Pip', '+6089555030')]

    # Untracked targeted DDL helper + batched lock-safe backfill helper + live drift verification.
    await pgdm.apply_ddl(pool, pgdm.AnalyzeTable(table="guest"), schema="desk")
    batched = await pgdm.backfill_batches(
        pool,
        AfterContract.Guest,
        where=AfterContract.Guest.peanut_points == 0,
        values={AfterContract.Guest.peanut_points: 10},
        batch_size=1,
    )
    rerun = await pgdm.backfill_batches(
        pool,
        AfterContract.Guest,
        where=AfterContract.Guest.peanut_points == 0,
        values={AfterContract.Guest.peanut_points: 10},
        batch_size=1,
    )
    assert batched == 2
    assert rerun == 0
    drift = await pgdm.check_drift(pool, tables=FINAL_TABLES, schema="desk")
    assert drift.in_sync
    print(f"batched={batched} rerun={rerun} live in_sync={drift.in_sync}")
    # => batched=2 rerun=0 live in_sync=True


async def setup(pool: pgd.Pool) -> None:
    await pgdm.ensure_pgdorm_schema(pool)
    await pgdm.sync_schema(pool, BASE_TABLES, title="init_guests")
    await pool.execute(
        pgd.insert_many(
            Guest,
            [
                Guest(
                    email="jumbo@savanna.org",
                    first_name="Jumbo",
                    last_name="Kalahari",
                    phone="+267 71-555-010",
                ),
                Guest(
                    email="bram@mammoth.org",
                    first_name="Bram",
                    last_name="Pleistocene",
                    phone="351 91-555-020",
                    peanut_points=25,
                ),
                Guest(
                    email="pip@borneo.org",
                    first_name="Pip",
                    last_name="Kinabatangan",
                    phone="+60 89-555-030",
                ),
            ],
        )
    )


async def run(pool: pgd.Pool) -> None:
    await expand_backfill_enforce_contract(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

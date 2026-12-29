# Multi-dormitory Row-Level Security (RLS) with 1-RTT transaction-scoped local_settings.
# Note: requires role `pgdorm_rls_user` (`CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;`
# with `GRANT pg_read_all_data, pg_write_all_data TO pgdorm_rls_user;` and default sequence grants).

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pgd
import pgdorm.migrate as pgdm
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Dormitory,
    FrontDeskNote,
    Guest,
    RatePlan,
    StayQuote,
)

SCHEMA = "ex_multitenancy_rls"
RLS_ROLE = "pgdorm_rls_user"
DORM_ID_SETTING = pgd.setting("app.dormitory_id", int)


async def configure_rls(pool: pgd.Pool) -> tuple[int, int]:
    await pool.create_all(*ACT1_TABLES, FrontDeskNote, RatePlan, StayQuote)
    lis, opo = await pool.all(
        pgd.insert(Dormitory)
        .values(
            [
                Dormitory(
                    code="LIS",
                    name="The Elephant Dormitory — Lisbon",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 5, 1),
                ),
                Dormitory(
                    code="OPO",
                    name="The Elephant Dormitory — Porto",
                    city="Porto",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 6, 1),
                ),
            ],
        )
        .returning(Dormitory)
    )
    # Typed DDL ops: FORCE RLS and bind a typed Setting[int] policy to `app.dormitory_id`.
    note_schema = FrontDeskNote.__pg_schema__ or "public"
    tenant_pred = FrontDeskNote.dormitory_id == DORM_ID_SETTING.current()
    await pgdm.apply_ddl(
        pool,
        pgdm.EnableRls(table=FrontDeskNote, force=True),
        pgdm.CreatePolicy(
            table=FrontDeskNote,
            name="dorm_isolation",
            cmd=pgdm.enums.PolicyCmd.ALL,
            using=tenant_pred,
            with_check=tenant_pred,
        ),
        schema=note_schema,
    )
    return lis.dormitory_id, opo.dormitory_id


async def exercise_tenant_isolation(pool: pgd.Pool, lis_id: int, opo_id: int) -> None:
    # `local_settings` fuses `BEGIN` + `set_config(..., true)` + DML + `COMMIT` in 1 RTT
    # and stays 100% safe under PgBouncer transaction pooling (settings reset at COMMIT).
    async with (
        pool.trace() as tr,
        pool.transaction(
            pgd.TxOptions(local_settings={DORM_ID_SETTING: lis_id}), role=pgd.Role(RLS_ROLE)
        ) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.add(
            pgd.insert(FrontDeskNote).values(
                FrontDeskNote(dormitory_id=lis_id, message="Extra peanuts for Jumbo")
            )
        )
    print(f"Lisbon write fused with set_config in {tr.rtts} RTT")
    # => Lisbon write fused with set_config in 1 RTT

    async with pool.transaction(
        pgd.TxOptions(local_settings={DORM_ID_SETTING: opo_id}), role=pgd.Role(RLS_ROLE)
    ) as tx:
        await tx.execute(
            pgd.insert(FrontDeskNote).values(
                FrontDeskNote(dormitory_id=opo_id, message="Warm mud bath for Bram")
            )
        )

    # Lisbon front desk sees ONLY Lisbon rows; Porto sees ONLY Porto rows.
    async with pool.transaction(
        pgd.TxOptions(local_settings={DORM_ID_SETTING: lis_id}),
        read_only=True,
        role=pgd.Role(RLS_ROLE),
    ) as tx_lis:
        lis_notes = await tx_lis.all(pgd.select(FrontDeskNote))
    print("Lisbon sees:", [(n.dormitory_id, n.message) for n in lis_notes])
    # => Lisbon sees: [(1, 'Extra peanuts for Jumbo')]

    async with pool.transaction(
        pgd.TxOptions(local_settings={DORM_ID_SETTING: opo_id}),
        read_only=True,
        role=pgd.Role(RLS_ROLE),
    ) as tx_opo:
        opo_notes = await tx_opo.all(pgd.select(FrontDeskNote))
    print("Porto sees:", [(n.dormitory_id, n.message) for n in opo_notes])
    # => Porto sees: [(2, 'Warm mud bath for Bram')]

    # Cross-tenant write attempt is blocked by PostgreSQL RLS WITH CHECK (SQLSTATE 42501).
    try:
        async with pool.transaction(
            pgd.TxOptions(local_settings={DORM_ID_SETTING: lis_id}), role=pgd.Role(RLS_ROLE)
        ) as tx_bad:
            await tx_bad.execute(
                pgd.insert(FrontDeskNote).values(
                    FrontDeskNote(dormitory_id=opo_id, message="Sneaky cross-tenant note")
                )
            )
    except pgd.errors.PostgresError as err:
        print(f"cross-tenant insert blocked by RLS: sqlstate={err.sqlstate}")
        # => cross-tenant insert blocked by RLS: sqlstate=42501


async def tenant_safe_rate_plans(pool: pgd.Pool, lis_id: int, opo_id: int) -> None:
    # A quote cites a plan through the composite FK (dormitory_id, rate_plan_id) -> rate_plan,
    # so Lisbon can only ever quote Lisbon's own plans.
    async with pool.pipeline() as pipe:
        h_plans = pipe.add(
            pgd.insert(RatePlan)
            .values(
                [
                    RatePlan(dormitory_id=lis_id, name="Lisbon Summer"),
                    RatePlan(dormitory_id=opo_id, name="Porto Winter"),
                ],
            )
            .returning(RatePlan)
        )
        h_jumbo = pipe.add(
            pgd.insert(Guest)
            .values(Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Savanna"))
            .returning(Guest)
        )
    lis_plan, opo_plan = h_plans.all()
    jumbo = h_jumbo.one()

    def quote(plan: RatePlan) -> StayQuote:
        return StayQuote(
            dormitory_id=lis_id,
            guest_id=jumbo.guest_id,
            rate_plan_id=plan.rate_plan_id,
            nightly_price=Decimal("240.00"),
        )

    summer = await pool.one(pgd.insert(StayQuote).values(quote(lis_plan)).returning(StayQuote))
    try:
        await pool.execute(pgd.insert(StayQuote).values(quote(opo_plan)))
    except pgd.errors.ForeignKeyViolationError:
        print("Lisbon cannot quote Porto's plan")
        # => Lisbon cannot quote Porto's plan

    # Retiring a plan clears only `rate_plan_id` (`ON DELETE SET NULL (rate_plan_id)`); the quote
    # keeps its NOT NULL `dormitory_id` instead of being deleted or orphaned across tenants.
    await pool.execute(pgd.delete(RatePlan).where(RatePlan.rate_plan_id == lis_plan.rate_plan_id))
    kept = await pool.one(
        pgd.select(StayQuote).where(StayQuote.stay_quote_id == summer.stay_quote_id)
    )
    print(f"quote kept for dormitory {kept.dormitory_id}, plan now {kept.rate_plan_id}")
    # => quote kept for dormitory 1, plan now None


async def setup(pool: pgd.Pool) -> tuple[int, int]:
    return await configure_rls(pool)


async def run(pool: pgd.Pool, ctx: tuple[int, int]) -> None:
    lis_id, opo_id = ctx
    await exercise_tenant_isolation(pool, lis_id, opo_id)
    await tenant_safe_rate_plans(pool, lis_id, opo_id)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

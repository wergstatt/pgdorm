# Multi-dormitory Row-Level Security (RLS) with 1-RTT transaction-scoped local_settings.
# Note: requires role `pgdorm_rls_user` (`CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS`).

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pg
import pgdorm.migrate as pgm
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


async def configure_rls(pool: pg.Pool) -> tuple[int, int]:
    await pool.create_all(*ACT1_TABLES, FrontDeskNote, RatePlan, StayQuote)
    lis, opo = await pool.all(
        pg.insert_many(
            Dormitory,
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
        ).returning(Dormitory)
    )
    # Typed DDL ops: grant schema privileges, FORCE RLS, and bind policy to `app.dormitory_id`.
    note_schema = FrontDeskNote.__pg_schema__ or "public"
    tenant_pred = "dormitory_id = cast(current_setting('app.dormitory_id', true) AS bigint)"
    await pgm.apply_ddl(
        pool,
        pgm.GrantSchema(schema=note_schema, role=RLS_ROLE, scope=pgm.enums.GrantScope.SCHEMA_USAGE),
        pgm.GrantSchema(schema=note_schema, role=RLS_ROLE, scope=pgm.enums.GrantScope.ALL_TABLES),
        pgm.GrantSchema(
            schema=note_schema, role=RLS_ROLE, scope=pgm.enums.GrantScope.ALL_SEQUENCES
        ),
        pgm.EnableRls(table=FrontDeskNote.__pg_table__, force=True),
        pgm.CreatePolicy(
            table=FrontDeskNote.__pg_table__,
            name="dorm_isolation",
            using_sql=tenant_pred,
            with_check_sql=tenant_pred,
        ),
        schema=note_schema,
    )
    return lis.dormitory_id, opo.dormitory_id


async def exercise_tenant_isolation(pool: pg.Pool, lis_id: int, opo_id: int) -> None:
    # `local_settings` fuses `BEGIN` + `set_config(..., true)` + DML + `COMMIT` in 1 RTT
    # and stays 100% safe under PgBouncer transaction pooling (settings reset at COMMIT).
    async with (
        pool.trace() as tr,
        pool.transaction(local_settings={"role": RLS_ROLE, "app.dormitory_id": str(lis_id)}) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.add(
            pg.insert(FrontDeskNote).values(
                FrontDeskNote(dormitory_id=lis_id, message="Extra peanuts for Jumbo")
            )
        )
    print(f"Lisbon write fused with set_config in {tr.rtts} RTT")
    # => Lisbon write fused with set_config in 1 RTT

    async with pool.transaction(
        local_settings={"role": RLS_ROLE, "app.dormitory_id": str(opo_id)}
    ) as tx:
        await tx.execute(
            pg.insert(FrontDeskNote).values(
                FrontDeskNote(dormitory_id=opo_id, message="Warm mud bath for Bram")
            )
        )

    # Lisbon front desk sees ONLY Lisbon rows; Porto sees ONLY Porto rows.
    async with pool.transaction(
        read_only=True,
        local_settings={"role": RLS_ROLE, "app.dormitory_id": str(lis_id)},
    ) as tx_lis:
        lis_notes = await tx_lis.all(pg.select(FrontDeskNote))
    print("Lisbon sees:", [(n.dormitory_id, n.message) for n in lis_notes])
    # => Lisbon sees: [(1, 'Extra peanuts for Jumbo')]

    async with pool.transaction(
        read_only=True,
        local_settings={"role": RLS_ROLE, "app.dormitory_id": str(opo_id)},
    ) as tx_opo:
        opo_notes = await tx_opo.all(pg.select(FrontDeskNote))
    print("Porto sees:", [(n.dormitory_id, n.message) for n in opo_notes])
    # => Porto sees: [(2, 'Warm mud bath for Bram')]

    # Cross-tenant write attempt is blocked by PostgreSQL RLS WITH CHECK (SQLSTATE 42501).
    try:
        async with pool.transaction(
            local_settings={"role": RLS_ROLE, "app.dormitory_id": str(lis_id)}
        ) as tx_bad:
            await tx_bad.execute(
                pg.insert(FrontDeskNote).values(
                    FrontDeskNote(dormitory_id=opo_id, message="Sneaky cross-tenant note")
                )
            )
    except pg.PostgresError as err:
        print(f"cross-tenant insert blocked by RLS: sqlstate={err.sqlstate}")
        # => cross-tenant insert blocked by RLS: sqlstate=42501


async def tenant_safe_rate_plans(pool: pg.Pool, lis_id: int, opo_id: int) -> None:
    # A quote cites a plan through the composite FK (dormitory_id, rate_plan_id) -> rate_plan,
    # so Lisbon can only ever quote Lisbon's own plans.
    async with pool.pipeline() as pipe:
        h_plans = pipe.add(
            pg.insert_many(
                RatePlan,
                [
                    RatePlan(dormitory_id=lis_id, name="Lisbon Summer"),
                    RatePlan(dormitory_id=opo_id, name="Porto Winter"),
                ],
            ).returning(RatePlan)
        )
        h_jumbo = pipe.add(
            pg.insert(Guest)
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

    summer = await pool.one(pg.insert(StayQuote).values(quote(lis_plan)).returning(StayQuote))
    try:
        await pool.execute(pg.insert(StayQuote).values(quote(opo_plan)))
    except pg.ForeignKeyViolationError:
        print("Lisbon cannot quote Porto's plan")
        # => Lisbon cannot quote Porto's plan

    # Retiring a plan clears only `rate_plan_id` (`ON DELETE SET NULL (rate_plan_id)`); the quote
    # keeps its NOT NULL `dormitory_id` instead of being deleted or orphaned across tenants.
    await pool.execute(pg.delete(RatePlan).where(RatePlan.rate_plan_id == lis_plan.rate_plan_id))
    kept = await pool.one(
        pg.select(StayQuote).where(StayQuote.stay_quote_id == summer.stay_quote_id)
    )
    print(f"quote kept for dormitory {kept.dormitory_id}, plan now {kept.rate_plan_id}")
    # => quote kept for dormitory 1, plan now None


async def setup(pool: pg.Pool) -> tuple[int, int]:
    return await configure_rls(pool)


async def run(pool: pg.Pool, ctx: tuple[int, int]) -> None:
    lis_id, opo_id = ctx
    await exercise_tenant_isolation(pool, lis_id, opo_id)
    await tenant_safe_rate_plans(pool, lis_id, opo_id)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

# Multi-dormitory Row-Level Security (RLS) with 1-RTT transaction-scoped local_settings.
# Note: requires role `pgdorm_rls_user` (`CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS`).

import asyncio

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL

SCHEMA = "ex_multitenancy_rls"
RLS_ROLE = "pgdorm_rls_user"


class DeskNote(pg.Table):
    desk_note_id: pg.Col[int] = pg.pk(default=pg.identity())
    dorm_code: pg.Col[str] = pg.col()
    room_number: pg.Col[str] = pg.col()
    message: pg.Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.dorm_code, cls.room_number),)


async def configure_rls(pool: pg.Pool) -> None:
    await pool.create_all(DeskNote)
    schema_name = str((await pool.one(pg.select_expr(pg.func("current_schema"))))[0])

    # Typed DDL ops: grant schema privileges, FORCE RLS, and bind policy to `app.dorm_code`.
    await pgm.apply_ddl(
        pool,
        pgm.grant_schema(schema_name, role=RLS_ROLE, scope=pgm.enums.GrantScope.SCHEMA_USAGE),
        pgm.grant_schema(schema_name, role=RLS_ROLE, scope=pgm.enums.GrantScope.ALL_TABLES),
        pgm.grant_schema(schema_name, role=RLS_ROLE, scope=pgm.enums.GrantScope.ALL_SEQUENCES),
        pgm.enable_rls(DeskNote, force=True),
        pgm.create_policy(
            DeskNote,
            name="dorm_isolation",
            using=DeskNote.dorm_code
            == pg.func("current_setting", "app.dorm_code", True, returns=str),
            with_check=DeskNote.dorm_code
            == pg.func("current_setting", "app.dorm_code", True, returns=str),
        ),
    )


async def exercise_tenant_isolation(pool: pg.Pool) -> None:
    # `local_settings` fuses `BEGIN` + `set_config(..., true)` + DML + `COMMIT` in 1 RTT
    # and stays 100% safe under PgBouncer transaction pooling (settings reset at COMMIT).
    async with (
        pool.trace() as tr,
        pool.transaction(local_settings={"role": RLS_ROLE, "app.dorm_code": "LIS"}) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.add(
            pg.insert(DeskNote).values(
                DeskNote(dorm_code="LIS", room_number="304", message="Extra peanuts for Jumbo")
            )
        )
    print(f"Lisbon write fused with set_config in {tr.rtts} RTT")
    # => Lisbon write fused with set_config in 1 RTT

    async with pool.transaction(local_settings={"role": RLS_ROLE, "app.dorm_code": "OPO"}) as tx:
        await tx.execute(
            pg.insert(DeskNote).values(
                DeskNote(dorm_code="OPO", room_number="201", message="Warm mud bath for Bram")
            )
        )

    # Lisbon front desk sees ONLY Lisbon rows; Porto sees ONLY Porto rows.
    async with pool.transaction(
        read_only=True,
        local_settings={"role": RLS_ROLE, "app.dorm_code": "LIS"},
    ) as tx_lis:
        lis_notes = await tx_lis.all(pg.select(DeskNote))
    print("Lisbon sees:", [(n.dorm_code, n.message) for n in lis_notes])
    # => Lisbon sees: [('LIS', 'Extra peanuts for Jumbo')]

    async with pool.transaction(
        read_only=True,
        local_settings={"role": RLS_ROLE, "app.dorm_code": "OPO"},
    ) as tx_opo:
        opo_notes = await tx_opo.all(pg.select(DeskNote))
    print("Porto sees:", [(n.dorm_code, n.message) for n in opo_notes])
    # => Porto sees: [('OPO', 'Warm mud bath for Bram')]

    # Cross-tenant write attempt is blocked by PostgreSQL RLS WITH CHECK (SQLSTATE 42501).
    try:
        async with pool.transaction(
            local_settings={"role": RLS_ROLE, "app.dorm_code": "LIS"}
        ) as tx_bad:
            await tx_bad.execute(
                pg.insert(DeskNote).values(
                    DeskNote(dorm_code="OPO", room_number="999", message="Sneaky cross-tenant note")
                )
            )
    except pg.PostgresError as err:
        print(f"cross-tenant insert blocked by RLS: sqlstate={err.sqlstate}")
        # => cross-tenant insert blocked by RLS: sqlstate=42501


async def run(pool: pg.Pool) -> None:
    await configure_rls(pool)
    await exercise_tenant_isolation(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

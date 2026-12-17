# Typed pg.jsonb(), Extension Author Toolkit, TemporalForeignKey, Exclude, DualPool, & tx.explain.

import asyncio
import os
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL

SCHEMA = "ext_jsonb"

# Declare extension dependencies, custom index access methods, and typed infix operators.
PG_TRGM = pg.Extension("pg_trgm")
BTREE_GIST = pg.Extension("btree_gist")
TIMESCALEDB = pg.Extension("timescaledb")

GIN_AM = pg.IndexAccessMethod("gin")
TRGM_SIMILAR = pg.InfixOp("%>", returns=bool, extension=PG_TRGM)
TRGM_DIST = pg.InfixOp("<->", returns=float, extension=PG_TRGM)


class ComfortPrefsV1(BaseModel):
    version: Literal["v1"] = "v1"
    pillow: str
    quiet_hours: bool = True


class ComfortPrefsV2(BaseModel):
    version: Literal["v2"] = "v2"
    pillow: str
    quiet_hours: bool = True
    ambient_temp_c: int = 20


type ComfortPrefs = Annotated[ComfortPrefsV1 | ComfortPrefsV2, Field(discriminator="version")]


class GuestPreference(pg.Table, schema=SCHEMA):
    guest_preference_id: pg.Col[int] = pg.pk()
    guest_handle: pg.Col[str] = pg.col(unique=True)
    bio: pg.Col[str]
    is_active: pg.Col[bool] = pg.col(default=True)
    prefs: pg.Col[ComfortPrefs] = pg.jsonb(index=True)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(
                cls.bio,
                using=GIN_AM,
                opclass="gin_trgm_ops",
                with_={"fastupdate": False},
            ),
        )


class CabanaWindow(pg.Table, schema=SCHEMA):
    cabana_window_id: pg.Col[int] = pg.pk()
    cabana_code: pg.Col[str]
    during: pg.Col[pg.Range[date]]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.cabana_code, cls.during),)


class CabanaHold(pg.Table, schema=SCHEMA):
    cabana_hold_id: pg.Col[int] = pg.pk()
    cabana_code: pg.Col[str]
    during: pg.Col[pg.Range[date]]
    confirmed: pg.Col[bool] = pg.col(default=True)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.TemporalForeignKey(
                (cls.cabana_code, cls.during),
                (CabanaWindow.cabana_code, CabanaWindow.during),
                on_delete=pg.enums.OnDelete.NO_ACTION,
            ),
            pg.Exclude(
                (cls.cabana_code, "="),
                (cls.during, "&&"),
                using=pg.enums.IndexMethod.GIST,
                where=cls.confirmed,
            ),
        )


class TelemetryReading(pg.Table, schema=SCHEMA):
    telemetry_reading_id: pg.Col[int] = pg.pk()
    recorded_at: pg.Col[datetime] = pg.partition_key()
    celsius: pg.Col[float]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.ExternalPartition(TIMESCALEDB, cls.recorded_at),)


EXT_REGISTRY = pg.Registry(
    GuestPreference,
    CabanaWindow,
    CabanaHold,
    extensions=(PG_TRGM, BTREE_GIST),
)


async def typed_jsonb_evolution(pool: pg.Pool) -> None:
    # Hydrate discriminated-union JSONB rows and filter with typed JSONB operators.
    rows = await pool.all(
        pg.select(GuestPreference)
        .where(
            GuestPreference.is_active
            & GuestPreference.prefs.json_contains({"quiet_hours": True})
            & GuestPreference.prefs.json_has_key("pillow")
        )
        .order_by(GuestPreference.guest_handle.asc())
    )
    summary = [(r.guest_handle, type(r.prefs).__name__, r.prefs.pillow) for r in rows]
    print(f"jsonb rows={summary}")
    # => jsonb rows=[('bram', 'ComfortPrefsV2', 'cedar'), ('jumbo', 'ComfortPrefsV1', 'feather')]

    v2_handles = await pool.scalars(
        pg.select(GuestPreference)
        .columns(GuestPreference.guest_handle)
        .where(
            GuestPreference.prefs.json_has_all_keys(["pillow", "ambient_temp_c"])
            & (GuestPreference.prefs.json_text("version") == "v2")
        )
    )
    print(f"v2 handles={v2_handles}")
    # => v2 handles=['bram']


async def extension_toolkit_and_srfs(pool: pg.Pool) -> None:
    # Run custom infix extension operators, ts_headline with RegConfig, and set-returning functions.
    fts_cfg: pg.RegConfig = "english"
    ranked = await pool.all(
        pg.select(GuestPreference)
        .columns(
            GuestPreference.guest_handle,
            pg.ts_headline(
                GuestPreference.bio,
                pg.plainto_tsquery("savanna", config=fts_cfg),
                config=fts_cfg,
            ).alias("snippet"),
        )
        .where(GuestPreference.bio.op(TRGM_SIMILAR, "savanna"))
        .order_by(GuestPreference.bio.op(TRGM_DIST, "savanna"))
    )
    print(f"trgm+headline={[(r[0], r[1]) for r in ranked]}")
    # => trgm+headline=[('jumbo', 'Loves quiet <b>savanna</b> mornings')]

    series_q: pg.FuncSelect = pg.select_from_func(
        pg.func("generate_series", pg.int4(1), pg.int4(3)),
        alias="gs",
    )
    nums = await pool.scalars(series_q.columns(series_q.col("gs", int)))
    tags_q = pg.select_from_func(
        pg.func("unnest", pg.text_array(["quiet", "ramp"])),
        alias="tag",
    )
    tags = await pool.scalars(tags_q.columns(tags_q.col("tag", str)))
    print(f"srfs nums={nums} tags={tags}")
    # => srfs nums=[1, 2, 3] tags=['quiet', 'ramp']

    ext_snap = pgm.snapshot_from_tables(TelemetryReading, schema=SCHEMA)
    print(f"external partition extensions={ext_snap.extensions}")
    # => external partition extensions=('timescaledb',)


async def temporal_fk_and_exclude(pool: pg.Pool) -> None:
    # Enforce temporal PERIOD foreign keys and partial EXCLUDE constraints in PostgreSQL.
    try:
        await pool.execute(
            pg.insert(CabanaHold).values(
                CabanaHold(
                    cabana_code="CAB-1",
                    during=pg.Range(date(2026, 7, 3), date(2026, 7, 6)),
                    confirmed=True,
                )
            )
        )
    except pg.ExclusionViolationError as exc:
        print(f"overlap blocked: sqlstate={exc.sqlstate}")
        # => overlap blocked: sqlstate=23P01

    try:
        await pool.execute(
            pg.insert(CabanaHold).values(
                CabanaHold(
                    cabana_code="CAB-1",
                    during=pg.Range(date(2026, 8, 1), date(2026, 8, 4)),
                    confirmed=True,
                )
            )
        )
    except pg.ForeignKeyViolationError as exc:
        print(f"outside window blocked: sqlstate={exc.sqlstate}")
        # => outside window blocked: sqlstate=23503

    # Introspect ExcludeSnapshot from live pg_catalog and compile AddExclude DDL cleanly.
    live = await pgm.introspect_schema(pool, SCHEMA)
    hold_snap = live.tables["cabana_hold"]
    assert hold_snap.foreign_keys[0].period is True
    ex = hold_snap.excludes[0]
    assert isinstance(ex, pgm.ExcludeSnapshot)
    ex_plan = pgm.compile_plan((pgm.AddExclude(table="cabana_hold", exclude=ex),), schema=SCHEMA)
    print(
        f"introspected period_fk={hold_snap.foreign_keys[0].period} "
        f"exclude_using={ex.using} ddl_steps={len(ex_plan.steps)}"
    )
    # => introspected period_fk=True exclude_using=gist ddl_steps=1


async def dual_pool_retry_and_tx_explain(pool: pg.Pool) -> None:
    # Inspect tx.explain() inside a transaction, run RetryPolicy, and verify DualPool routing.
    async with pool.transaction() as tx:
        plan = await tx.explain(pg.select(GuestPreference).where(GuestPreference.is_active))
    print(f"tx.explain ok={bool(plan.node_types)}")
    # => tx.explain ok=True

    async def _count_active(tx: pg.Transaction) -> int:
        val = await tx.scalar(
            pg.select(GuestPreference).columns(pg.count()).where(GuestPreference.is_active)
        )
        return int(val or 0)

    active = await pool.retry_transaction(
        _count_active,
        isolation=pg.enums.IsolationLevel.SERIALIZABLE,
        retry=pg.RetryPolicy(max_attempts=3),
    )

    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)
    async with await pg.DualPool.connect(dsn, dsn) as dual:
        stats: pg.DualPoolStats = dual.stats()
        count_via_tx = await dual.scalar(
            pg.select(GuestPreference).columns(pg.count()).where(GuestPreference.is_active)
        )
        print(
            f"dual ok={stats.tx.connections_open >= 1 and stats.direct.connections_open >= 1} "
            f"active={active} via_tx={count_via_tx}"
        )
        # => dual ok=True active=2 via_tx=2


async def setup(pool: pg.Pool) -> None:
    await pool.create_all(EXT_REGISTRY)
    await pool.execute(
        pg.insert_many(
            GuestPreference,
            [
                GuestPreference(
                    guest_handle="jumbo",
                    bio="Loves quiet savanna mornings",
                    prefs=ComfortPrefsV1(pillow="feather"),
                ),
                GuestPreference(
                    guest_handle="bram",
                    bio="Prefers cool coastal evenings",
                    prefs=ComfortPrefsV2(pillow="cedar", ambient_temp_c=18),
                ),
            ],
        )
    )
    await pool.execute(
        pg.insert(CabanaWindow).values(
            CabanaWindow(
                cabana_code="CAB-1",
                during=pg.Range(date(2026, 7, 1), date(2026, 7, 10)),
            )
        )
    )
    await pool.execute(
        pg.insert(CabanaHold).values(
            CabanaHold(
                cabana_code="CAB-1",
                during=pg.Range(date(2026, 7, 2), date(2026, 7, 5)),
                confirmed=True,
            )
        )
    )


async def run(pool: pg.Pool) -> None:
    await typed_jsonb_evolution(pool)
    await extension_toolkit_and_srfs(pool)
    await temporal_fk_and_exclude(pool)
    await dual_pool_retry_and_tx_explain(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

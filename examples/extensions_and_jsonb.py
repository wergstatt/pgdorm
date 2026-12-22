# Typed pg.jsonb(), Extension Author Toolkit, TemporalForeignKey, Exclude, DualPool,
# pg.logical_fk, immutable write-once columns, and tx.iterate_keyed().

import asyncio
import os
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.typing as pgt
from schema import DATABASE_URL

SCHEMA = "ext_jsonb"
LEGACY_SCHEMA = "ext_legacy"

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
                pg.Index.col(cls.bio, opclass="gin_trgm_ops"),
                using=GIN_AM,
                with_={"fastupdate": False},
            ),
        )


class CabanaWindow(pg.Table, schema=SCHEMA):
    cabana_window_id: pg.Col[int] = pg.pk()
    cabana_code: pg.Col[str]
    during: pg.Col[pg.Range[date]]
    location: pg.Col[pg.Point | None] = pg.col(default=None)
    bounds: pg.Col[pg.Box | None] = pg.col(default=None)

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


class LegacyCustomer(pg.Table, schema=LEGACY_SCHEMA, read_only=True):
    legacy_customer_id: pg.Col[int] = pg.pk()
    email: pg.Col[str]


class ExternalOrder(pg.Table, schema=SCHEMA):
    external_order_id: pg.Col[int] = pg.pk()
    order_uuid: pg.Col[UUID] = pg.public_id(version=7, server_managed=False, default=pg.UNSET)
    legacy_customer_id: pg.Col[int] = pg.logical_fk(
        LegacyCustomer.legacy_customer_id, immutable=True
    )
    origin_code: pg.Col[str] = pg.col(immutable=True)
    delta_cents: pg.Col[int]
    notes: pg.Col[str] = pg.col(default=pg.ServerDefault(sql="'initial'"))


class StageNodeRoot(pg.Table, temp=pg.enums.OnCommit.DROP):
    node_id: pg.Col[int] = pg.pk()
    root_id: pg.Col[int] = pg.col()


EXT_REGISTRY = pg.Registry(
    GuestPreference,
    CabanaWindow,
    CabanaHold,
    ExternalOrder,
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

    series_q: pgt.FuncSelect[pgt.ResultRow] = pg.select_from_func(
        pg.func("generate_series", pg.lit(1, pg_type=pg.Int4), pg.lit(3, pg_type=pg.Int4)),
        alias="gs",
    )
    nums = await pool.scalars(series_q.columns(series_q.col("gs", int)))
    tags_q = pg.select_from_func(
        pg.func("unnest", pg.lit(["quiet", "ramp"], pg_type=list[str])),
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
        options=pg.TxOptions(isolation=pg.enums.IsolationLevel.SERIALIZABLE),
        retry=pg.RetryPolicy(max_attempts=3),
    )

    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)
    async with await pg.DualPool.connect(dsn, dsn) as dual:
        stats: pgt.DualPoolStats = dual.stats()
        count_via_tx = await dual.scalar(
            pg.select(GuestPreference).columns(pg.count()).where(GuestPreference.is_active)
        )
        print(
            f"dual ok={stats.tx.connections_open >= 1 and stats.direct.connections_open >= 1} "
            f"active={active} via_tx={count_via_tx}"
        )
        # => dual ok=True active=2 via_tx=2


async def logical_fk_and_immutability(pool: pg.Pool) -> None:
    # Join via pg.logical_fk, preserve client public_id UUIDs, keep immutable cols, and negate cols.
    client_uid = UUID("01900000-0000-7000-8000-000000000042")
    customer = await pool.one(pg.select(LegacyCustomer).order_by(LegacyCustomer.legacy_customer_id))
    inserted = await pool.one(
        pg.insert(ExternalOrder)
        .values(
            ExternalOrder(
                order_uuid=client_uid,
                legacy_customer_id=customer.legacy_customer_id,
                origin_code="PORT-01",
                delta_cents=250,
                notes="initial",
            )
        )
        .returning(ExternalOrder)
    )
    # Auto-resolved logical_fk join + unary negation (-col).
    joined_email, negated_delta = await pool.one(
        pg.select(ExternalOrder)
        .join(LegacyCustomer)
        .columns(LegacyCustomer.email, -ExternalOrder.delta_cents)
        .where(ExternalOrder.order_uuid == client_uid)
    )
    # Upsert(by_name=True) updates mutable `notes` while preserving immutable columns.
    upserted = await pool.one(
        pg.insert(ExternalOrder)
        .values(
            ExternalOrder(
                order_uuid=client_uid,
                legacy_customer_id=customer.legacy_customer_id,
                origin_code="IGNORED",
                delta_cents=250,
                notes="amended",
            )
        )
        .on_conflict_do_update(ExternalOrder.order_uuid, by_name=True)
        .returning(ExternalOrder)
    )
    print(
        f"logical_fk email={joined_email} neg={negated_delta} "
        f"uid_ok={inserted.order_uuid == client_uid}"
    )
    # => logical_fk email=legacy@savanna.org neg=-250 uid_ok=True
    print(f"immutable origin={upserted.origin_code} notes={upserted.notes}")
    # => immutable origin=PORT-01 notes=amended


async def keyed_fixpoint_and_alias_dml(pool: pg.Pool) -> None:
    # Run pure-SQL USING KEY pointer-jumping in pg_temp via tx.iterate_keyed() + Table.alias() DML.
    def jump_step(state: type[StageNodeRoot]) -> pgt.Update[StageNodeRoot]:
        gp = state.alias("gp")
        return (
            pg.update(state)
            .from_(gp)
            .set(root_id=gp.root_id)
            .where((state.root_id == gp.node_id) & (gp.root_id != state.root_id))
        )

    async with pool.transaction() as tx:
        res = await tx.iterate_keyed(
            StageNodeRoot,
            seed=pg.insert_many(
                StageNodeRoot,
                [
                    StageNodeRoot(node_id=1, root_id=1),
                    StageNodeRoot(node_id=2, root_id=1),
                    StageNodeRoot(node_id=3, root_id=2),
                    StageNodeRoot(node_id=4, root_id=3),
                    StageNodeRoot(node_id=5, root_id=4),
                ],
            ),
            step=jump_step,
        )
        roots = await tx.all(
            pg.select(StageNodeRoot)
            .columns(StageNodeRoot.node_id, StageNodeRoot.root_id)
            .order_by(StageNodeRoot.node_id.asc())
        )
    print(
        f"fixpoint rounds={res.rounds} updates={res.total_updates} "
        f"rows={res.row_count} roots={roots}"
    )
    # => fixpoint rounds=3 updates=5 rows=5 roots=[(1, 1), (2, 1), (3, 1), (4, 1), (5, 1)]


async def setup(pool: pg.Pool) -> None:
    await pool.create_all(EXT_REGISTRY)

    # Seed the pre-existing external legacy table outside EXT_REGISTRY.
    class LegacyCustomer(pg.Table, schema=LEGACY_SCHEMA):
        legacy_customer_id: pg.Col[int] = pg.pk()
        email: pg.Col[str]

    await pool.create_all(LegacyCustomer)
    await pool.execute(pg.insert(LegacyCustomer).values(LegacyCustomer(email="legacy@savanna.org")))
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
    win = await pool.one(
        pg.insert(CabanaWindow)
        .values(
            CabanaWindow(
                cabana_code="CAB-1",
                during=pg.Range(date(2026, 7, 1), date(2026, 7, 10)),
                location=pg.Point(38.72, -9.14),
                bounds=pg.Box(pg.Point(12.0, 6.0), pg.Point(0.0, 0.0)),
            )
        )
        .returning(CabanaWindow)
    )
    assert win.location == pg.Point(38.72, -9.14)
    assert win.bounds == pg.Box.from_bounds(0.0, 0.0, 12.0, 6.0)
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
    await logical_fk_and_immutability(pool)
    await keyed_fixpoint_and_alias_dml(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.drop_schema(LEGACY_SCHEMA, cascade=True)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

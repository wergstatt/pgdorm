# Typed pgd.jsonb(), Extension Author Toolkit, TemporalForeignKey, Exclude, DualPool,
# pgd.logical_fk, immutable write-once columns, and tx.iterate_keyed().

import asyncio
import os
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.typing as pgt
from schema import DATABASE_URL

SCHEMA = "ext_jsonb"
LEGACY_SCHEMA = "ext_legacy"

# Declare extension dependencies, custom index access methods, and typed infix operators.
PG_TRGM = pgd.Extension("pg_trgm")
BTREE_GIST = pgd.Extension("btree_gist")
TIMESCALEDB = pgd.Extension("timescaledb")

GIN_AM = pgd.IndexAccessMethod("gin")
TRGM_SIMILAR = pgd.InfixOp("%>", returns=bool, extension=PG_TRGM)
TRGM_DIST = pgd.InfixOp("<->", returns=float, extension=PG_TRGM)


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


class GuestPreference(pgd.Table, schema=SCHEMA):
    guest_preference_id: pgd.Col[int] = pgd.pk()
    guest_handle: pgd.Col[str] = pgd.col(unique=True)
    bio: pgd.Col[str]
    is_active: pgd.Col[bool] = pgd.col(default=True)
    # Promote fields you want to filter or index on to real columns next to the jsonb document.
    prefs_version: pgd.Col[str] = pgd.col(index=True)
    quiet_hours: pgd.Col[bool] = pgd.col(default=True)
    prefs: pgd.Col[ComfortPrefs] = pgd.jsonb()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Index(
                pgd.Index.col(cls.bio, opclass="gin_trgm_ops"),
                using=GIN_AM,
                with_={"fastupdate": False},
            ),
        )


class CabanaWindow(pgd.Table, schema=SCHEMA):
    cabana_window_id: pgd.Col[int] = pgd.pk()
    cabana_code: pgd.Col[str]
    during: pgd.Col[pgd.types.Range[date]]
    location: pgd.Col[pgd.types.Point | None] = pgd.col(default=None)
    bounds: pgd.Col[pgd.types.Box | None] = pgd.col(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.TemporalUnique(cls.cabana_code, cls.during),)


class CabanaHold(pgd.Table, schema=SCHEMA):
    cabana_hold_id: pgd.Col[int] = pgd.pk()
    cabana_code: pgd.Col[str]
    during: pgd.Col[pgd.types.Range[date]]
    confirmed: pgd.Col[bool] = pgd.col(default=True)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.TemporalForeignKey(
                (cls.cabana_code, cls.during),
                (CabanaWindow.cabana_code, CabanaWindow.during),
                on_delete=pgd.enums.OnDelete.NO_ACTION,
            ),
            pgd.Exclude(
                (cls.cabana_code, "="),
                (cls.during, "&&"),
                using=pgd.enums.IndexMethod.GIST,
                where=cls.confirmed,
            ),
        )


class TelemetryReading(pgd.Table, schema=SCHEMA):
    telemetry_reading_id: pgd.Col[int] = pgd.pk()
    recorded_at: pgd.Col[datetime] = pgd.partition_key()
    celsius: pgd.Col[float]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.ExternalPartition(TIMESCALEDB, cls.recorded_at),)


class LegacyCustomer(pgd.Table, schema=LEGACY_SCHEMA, read_only=True):
    legacy_customer_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[str]


class ExternalOrder(pgd.Table, schema=SCHEMA):
    external_order_id: pgd.Col[int] = pgd.pk()
    order_uuid: pgd.Col[UUID] = pgd.public_id(version=7, server_managed=False, default=pgd.UNSET)
    legacy_customer_id: pgd.Col[int] = pgd.logical_fk(
        LegacyCustomer.legacy_customer_id, immutable=True
    )
    origin_code: pgd.Col[str] = pgd.col(immutable=True)
    delta_cents: pgd.Col[int]
    notes: pgd.Col[str] = pgd.col(default=pgd.ServerDefault(sql="'initial'"))


class StageNodeRoot(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    node_id: pgd.Col[int] = pgd.pk()
    root_id: pgd.Col[int] = pgd.col()


EXT_REGISTRY = pgd.Registry(
    GuestPreference,
    CabanaWindow,
    CabanaHold,
    ExternalOrder,
    extensions=(PG_TRGM, BTREE_GIST),
)


async def typed_jsonb_evolution(pool: pgd.Pool) -> None:
    # Filter on promoted relational columns, then inspect the typed ComfortPrefs model in Python.
    rows = await pool.all(
        pgd.select(GuestPreference)
        .where(GuestPreference.is_active & GuestPreference.quiet_hours)
        .order_by(GuestPreference.guest_handle.asc())
    )
    summary = [(r.guest_handle, type(r.prefs).__name__, r.prefs.pillow) for r in rows]
    print(f"jsonb rows={summary}")
    # => jsonb rows=[('bram', 'ComfortPrefsV2', 'cedar'), ('jumbo', 'ComfortPrefsV1', 'feather')]

    v2_rows = await pool.all(
        pgd.select(GuestPreference)
        .where(GuestPreference.prefs_version == "v2")
        .order_by(GuestPreference.guest_handle.asc())
    )
    cool_handles = [
        r.guest_handle
        for r in v2_rows
        if isinstance(r.prefs, ComfortPrefsV2) and r.prefs.ambient_temp_c <= 20
    ]
    print(f"v2 cool handles={cool_handles}")
    # => v2 cool handles=['bram']


async def extension_toolkit_and_srfs(pool: pgd.Pool) -> None:
    # Run custom infix extension operators, ts_headline with RegConfig, and set-returning functions.
    fts_cfg: pgd.types.RegConfig = "english"
    ranked = await pool.all(
        pgd.select(GuestPreference)
        .columns(
            GuestPreference.guest_handle,
            pgd.fn.ts_headline(
                GuestPreference.bio,
                pgd.fn.plainto_tsquery("savanna", config=fts_cfg),
                config=fts_cfg,
            ).alias("snippet"),
        )
        .where(GuestPreference.bio.op(TRGM_SIMILAR, "savanna"))
        .order_by(GuestPreference.bio.op(TRGM_DIST, "savanna"))
    )
    print(f"trgm+headline={[(r[0], r[1]) for r in ranked]}")
    # => trgm+headline=[('jumbo', 'Loves quiet <b>savanna</b> mornings')]

    series_q: pgt.FuncSelect[pgt.ResultRow] = pgd.select_from_func(
        pgd.func(
            "generate_series",
            pgd.lit(1, pg_type=pgd.types.Int4),
            pgd.lit(3, pg_type=pgd.types.Int4),
        ),
        alias="gs",
    )
    nums = await pool.scalars(series_q.columns(series_q.col("gs", int)))
    tags_q = pgd.select_from_func(
        pgd.func("unnest", pgd.lit(["quiet", "ramp"], pg_type=list[str])),
        alias="tag",
    )
    tags = await pool.scalars(tags_q.columns(tags_q.col("tag", str)))
    print(f"srfs nums={nums} tags={tags}")
    # => srfs nums=[1, 2, 3] tags=['quiet', 'ramp']

    ext_snap = pgdm.snapshot_from_tables(TelemetryReading, schema=SCHEMA)
    print(f"external partition extensions={ext_snap.extensions}")
    # => external partition extensions=('timescaledb',)


async def temporal_fk_and_exclude(pool: pgd.Pool) -> None:
    # Enforce temporal PERIOD foreign keys and partial EXCLUDE constraints in PostgreSQL.
    try:
        await pool.execute(
            pgd.insert(CabanaHold).values(
                CabanaHold(
                    cabana_code="CAB-1",
                    during=pgd.types.Range(date(2026, 7, 3), date(2026, 7, 6)),
                    confirmed=True,
                )
            )
        )
    except pgd.errors.ExclusionViolationError as exc:
        print(f"overlap blocked: sqlstate={exc.sqlstate}")
        # => overlap blocked: sqlstate=23P01

    try:
        await pool.execute(
            pgd.insert(CabanaHold).values(
                CabanaHold(
                    cabana_code="CAB-1",
                    during=pgd.types.Range(date(2026, 8, 1), date(2026, 8, 4)),
                    confirmed=True,
                )
            )
        )
    except pgd.errors.ForeignKeyViolationError as exc:
        print(f"outside window blocked: sqlstate={exc.sqlstate}")
        # => outside window blocked: sqlstate=23503

    # Introspect ExcludeSnapshot from live pg_catalog and compile AddExclude DDL cleanly.
    live = await pgdm.introspect_schema(pool, SCHEMA)
    hold_snap = live.tables["cabana_hold"]
    assert hold_snap.foreign_keys[0].period is True
    ex = hold_snap.excludes[0]
    assert isinstance(ex, pgdm.ExcludeSnapshot)
    ex_plan = pgdm.compile_plan((pgdm.AddExclude(table="cabana_hold", exclude=ex),), schema=SCHEMA)
    print(
        f"introspected period_fk={hold_snap.foreign_keys[0].period} "
        f"exclude_using={ex.using} ddl_steps={len(ex_plan.steps)}"
    )
    # => introspected period_fk=True exclude_using=gist ddl_steps=1


async def dual_pool_retry_and_tx_explain(pool: pgd.Pool) -> None:
    # Inspect tx.explain() inside a transaction, run RetryPolicy, and verify DualPool routing.
    async with pool.transaction() as tx:
        plan = await tx.explain(pgd.select(GuestPreference).where(GuestPreference.is_active))
    print(f"tx.explain ok={bool(plan.node_types)}")
    # => tx.explain ok=True

    async def _count_active(tx: pgd.Transaction) -> int:
        val = await tx.scalar(
            pgd.select(GuestPreference).columns(pgd.fn.count()).where(GuestPreference.is_active)
        )
        return int(val or 0)

    active = await pool.retry_transaction(
        _count_active,
        options=pgd.TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE),
        retry=pgd.RetryPolicy(max_attempts=3),
    )

    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)
    async with await pgd.DualPool.connect(dsn, dsn) as dual:
        stats: pgt.DualPoolStats = dual.stats()
        count_via_tx = await dual.scalar(
            pgd.select(GuestPreference).columns(pgd.fn.count()).where(GuestPreference.is_active)
        )
        print(
            f"dual ok={stats.tx.connections_open >= 1 and stats.direct.connections_open >= 1} "
            f"active={active} via_tx={count_via_tx}"
        )
        # => dual ok=True active=2 via_tx=2


async def logical_fk_and_immutability(pool: pgd.Pool) -> None:
    # Join via pgd.logical_fk, keep client public_id UUIDs, keep immutable cols, and negate cols.
    client_uid = UUID("01900000-0000-7000-8000-000000000042")
    customer = await pool.one(
        pgd.select(LegacyCustomer).order_by(LegacyCustomer.legacy_customer_id)
    )
    inserted = await pool.one(
        pgd.insert(ExternalOrder)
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
        pgd.select(ExternalOrder)
        .join(LegacyCustomer)
        .columns(LegacyCustomer.email, -ExternalOrder.delta_cents)
        .where(ExternalOrder.order_uuid == client_uid)
    )
    # Upsert(by_name=True) updates mutable `notes` while preserving immutable columns.
    upserted = await pool.one(
        pgd.insert(ExternalOrder)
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


async def keyed_fixpoint_and_alias_dml(pool: pgd.Pool) -> None:
    # Run pure-SQL USING KEY pointer-jumping in pg_temp via tx.iterate_keyed() + Table.alias() DML.
    def jump_step(state: type[StageNodeRoot]) -> pgt.Update[StageNodeRoot]:
        gp = state.alias("gp")
        return (
            pgd.update(state)
            .from_(gp)
            .set(root_id=gp.root_id)
            .where((state.root_id == gp.node_id) & (gp.root_id != state.root_id))
        )

    async with pool.transaction() as tx:
        res = await tx.iterate_keyed(
            StageNodeRoot,
            seed=pgd.insert_many(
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
            pgd.select(StageNodeRoot)
            .columns(StageNodeRoot.node_id, StageNodeRoot.root_id)
            .order_by(StageNodeRoot.node_id.asc())
        )
    print(
        f"fixpoint rounds={res.rounds} updates={res.total_updates} "
        f"rows={res.row_count} roots={roots}"
    )
    # => fixpoint rounds=3 updates=5 rows=5 roots=[(1, 1), (2, 1), (3, 1), (4, 1), (5, 1)]


async def setup(pool: pgd.Pool) -> None:
    await pool.create_all(EXT_REGISTRY)

    # Seed the pre-existing external legacy table outside EXT_REGISTRY.
    class LegacyCustomer(pgd.Table, schema=LEGACY_SCHEMA):
        legacy_customer_id: pgd.Col[int] = pgd.pk()
        email: pgd.Col[str]

    await pool.create_all(LegacyCustomer)
    await pool.execute(
        pgd.insert(LegacyCustomer).values(LegacyCustomer(email="legacy@savanna.org"))
    )
    await pool.execute(
        pgd.insert_many(
            GuestPreference,
            [
                GuestPreference(
                    guest_handle="jumbo",
                    bio="Loves quiet savanna mornings",
                    prefs_version="v1",
                    quiet_hours=True,
                    prefs=ComfortPrefsV1(pillow="feather"),
                ),
                GuestPreference(
                    guest_handle="bram",
                    bio="Prefers cool coastal evenings",
                    prefs_version="v2",
                    quiet_hours=True,
                    prefs=ComfortPrefsV2(pillow="cedar", ambient_temp_c=18),
                ),
            ],
        )
    )
    win = await pool.one(
        pgd.insert(CabanaWindow)
        .values(
            CabanaWindow(
                cabana_code="CAB-1",
                during=pgd.types.Range(date(2026, 7, 1), date(2026, 7, 10)),
                location=pgd.types.Point(38.72, -9.14),
                bounds=pgd.types.Box(pgd.types.Point(12.0, 6.0), pgd.types.Point(0.0, 0.0)),
            )
        )
        .returning(CabanaWindow)
    )
    assert win.location == pgd.types.Point(38.72, -9.14)
    assert win.bounds == pgd.types.Box.from_bounds(0.0, 0.0, 12.0, 6.0)
    await pool.execute(
        pgd.insert(CabanaHold).values(
            CabanaHold(
                cabana_code="CAB-1",
                during=pgd.types.Range(date(2026, 7, 2), date(2026, 7, 5)),
                confirmed=True,
            )
        )
    )


async def run(pool: pgd.Pool) -> None:
    await typed_jsonb_evolution(pool)
    await extension_toolkit_and_srfs(pool)
    await temporal_fk_and_exclude(pool)
    await dual_pool_retry_and_tx_explain(pool)
    await logical_fk_and_immutability(pool)
    await keyed_fixpoint_and_alias_dml(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.drop_schema(LEGACY_SCHEMA, cascade=True)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())

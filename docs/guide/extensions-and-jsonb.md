# Extensions, Typed JSONB & Temporal Constraints

Model strongly typed, version-evolving `JSONB` payloads with `pgd.jsonb()`, declare first-class PostgreSQL extensions and custom index/operator classes with the Extension Author Toolkit, enforce temporal `PERIOD` foreign keys and `EXCLUDE` constraints, and route PgBouncer workloads cleanly with `pgd.DualPool` and transactional `tx.explain()`.

---

## 1. Typed `pgd.jsonb()` with Schema Evolution

Model **strongly typed `pgd.jsonb()` columns** backed by Pydantic `BaseModel` (non-`RootModel`), `@dataclass`, `TypedDict`, or a discriminated `Union` for zero-downtime schema evolution. Pydantic stays lazily imported (`pydantic` is not loaded on `import pgdorm`), and every write and read is validated through a cached `TypeAdapter` (for untyped `dict` document bags or SQL JSON querying, see [When NOT to Use `pgdorm`](when-not-to-use.md#1-untyped-document-centric-jsonb-schemas-sql-json-querying)):

<!-- dorm:code extensions_and_jsonb#ComfortPrefsV1 -->
```python title="examples/extensions_and_jsonb.py · ComfortPrefsV1"
class ComfortPrefsV1(BaseModel):
    version: Literal["v1"] = "v1"
    pillow: str
    quiet_hours: bool = True
```
<!-- /dorm:code -->

<!-- dorm:code extensions_and_jsonb#ComfortPrefsV2 -->
```python title="examples/extensions_and_jsonb.py · ComfortPrefsV2"
class ComfortPrefsV2(BaseModel):
    version: Literal["v2"] = "v2"
    pillow: str
    quiet_hours: bool = True
    ambient_temp_c: int = 20
```
<!-- /dorm:code -->

<!-- dorm:code extensions_and_jsonb#GuestPreference -->
```python title="examples/extensions_and_jsonb.py · GuestPreference"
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
```
<!-- /dorm:code -->

`pgd.jsonb()` stores and loads whole typed documents only — `pgdorm` intentionally omits SQL JSON operators and JSON builder functions. Whenever you want to filter or index on a field, promote it to its own real column alongside the `jsonb` document, or load the typed model and filter in Python (whole-document `==`, `!=`, `is_null()`, `is_not_null()`, and `is_distinct_from()` remain supported):

<!-- dorm:code extensions_and_jsonb#typed_jsonb_evolution -->
```python title="examples/extensions_and_jsonb.py · typed_jsonb_evolution" hl_lines="10 23"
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
```
<!-- /dorm:code -->

---

## 2. Extension Author Toolkit (`Extension`, `IndexAccessMethod`, `InfixOp`, SRFs)

Declare extension dependencies (`pgd.Extension`), custom index access methods (`pgd.IndexAccessMethod`), index storage parameters (`pgd.Index(..., using=..., with_=...)`), and typed infix operators (`pgd.InfixOp` + `Expr.op()`) so PostgreSQL GiST, GIN, HNSW, and IVFFlat indexes fire naturally from typed Python queries.

Use `pgd.lit(..., pg_type=pgd.types.Int4)`, `pgd.lit(..., pg_type=list[str])`, `pgd.types.RegConfig`, `pgd.fn.ts_headline()`, `pgd.select_from_func()` (returning a `pgt.FuncSelect`), and `pgd.ExternalPartition` for extension-managed partitions (such as hypertables):

<!-- dorm:code extensions_and_jsonb#extension_toolkit_and_srfs -->
```python title="examples/extensions_and_jsonb.py · extension_toolkit_and_srfs" hl_lines="18 35 39"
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
```
<!-- /dorm:code -->

Register extensions alongside your tables in `pgd.Registry(..., extensions=(...))` (or let `pgdorm` infer them automatically from `CustomType`, `IndexAccessMethod`, `InfixOp`, `Exclude`, `TemporalUnique`, `TemporalForeignKey`, and `ExternalPartition`) so `pool.create_all(EXT_REGISTRY)` and `pgdm.MigrationApp(EXT_REGISTRY)` install them automatically in dependency order.

### TimescaleDB Hypertables with Foreign Keys

When converting a `pgd.ExternalPartition` table into a TimescaleDB hypertable, declare your time-column index explicitly on the model and pass `create_default_indexes => false` to `create_hypertable(...)` so TimescaleDB does not attach an undeclared index that would later show up as schema drift:

<!-- dorm:test-code tests/test_support/model_fixtures.py#timescaledb_hypertable_fk title="TimescaleDB hypertable with FK & explicit time index" -->
```python title="TimescaleDB hypertable with FK & explicit time index"
class TsSensor(pgd.Table, schema="ts"):
    ts_sensor_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str]


class TsMetric(pgd.Table, schema="ts"):
    ts_metric_id: pgd.Col[int] = pgd.pk()
    ts_sensor_id: pgd.Col[int] = pgd.fk(TsSensor, on_delete=OnDelete.CASCADE)
    recorded_at: pgd.Col[datetime] = pgd.partition_key()
    celsius: pgd.Col[float]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.ExternalPartition(TIMESCALEDB, cls.recorded_at),
            pgd.Index(pgd.Index.desc(cls.recorded_at)),
        )


async def convert_metric_hypertable(tx: pgd.Transaction) -> None:
    await tx.execute(
        pgd.select_expr(
            pgd.func(
                "create_hypertable",
                pgd.lit("ts.ts_metric").cast("regclass", returns=int),
                pgd.lit("recorded_at"),
                named={"create_default_indexes": False, "if_not_exists": True},
            )
        )
    )
```
<!-- /dorm:test-code -->

Run `convert_metric_hypertable` inside a `pgdm.RunPython` migration step (or right after `pgdm.sync_schema(pool, [TsSensor, TsMetric])`).

**End-to-end TimescaleDB hypertable checklist:**

1. Declare `TIMESCALEDB = pgd.Extension("timescaledb")` and register your tables in `pgd.Registry` (or let `ExternalPartition(TIMESCALEDB, ...)` auto-discover the extension).
2. Add `pgd.ExternalPartition(TIMESCALEDB, cls.recorded_at)` **and** an explicit time-column `pgd.Index(...)` in `__constraints__()` so `pgdorm` manages the index declaratively.
3. Render and apply the schema migration (`pgdorm migration render` → `pgdorm migration upgrade`, or `pgdm.sync_schema`) to install `timescaledb`, create the parent table, foreign keys, and explicit index.
4. Convert the table in a `pgdm.RunPython` step calling `create_hypertable(..., create_default_indexes => false, if_not_exists => true)` — omitting `create_default_indexes => false` lets TimescaleDB create an undeclared default index that will later appear as schema drift.

When rows are inserted into `ts.ts_metric`, TimescaleDB creates child chunk tables in `_timescaledb_internal` and copies the parent foreign keys onto them; `pgdorm.migrate` automatically excludes child tables registered in `pg_inherits` from closed-world cross-boundary FK checks while continuing to check the parent hypertable and any standalone unmanaged tables.

### Complete `pgvector` Example (`TypeDecorator`, HNSW Index & Cosine Search)

Combine `pgd.Extension("vector")`, a `pgd.types.TypeDecorator` converting Python `list[float]` embeddings to `vector(N)` text literals, `pgd.types.CustomType(..., extension=...)` for automatic extension discovery, `pgd.IndexAccessMethod("hnsw")`, and `pgd.InfixOp("<=>", returns=float)` for typed nearest-neighbor queries:

<!-- dorm:test-code tests/test_support/ext_fixtures.py#pgvector_complete title="Complete pgvector model, HNSW index & cosine KNN search" -->
```python title="Complete pgvector model, HNSW index & cosine KNN search"
VECTOR_EXT = pgd.Extension("vector")
HNSW_AM = pgd.IndexAccessMethod("hnsw", extension=VECTOR_EXT)
COSINE_DIST = pgd.InfixOp("<=>", returns=float, extension=VECTOR_EXT)


class Vector3(pgd.types.TypeDecorator[list[float], str]):
    impl = "vector(3)"

    def process_bind_param(self, value: list[float]) -> str:
        if len(value) != 3:
            raise ValueError(f"Expected 3-dimensional vector, got {len(value)}")
        return "[" + ",".join(str(float(v)) for v in value) + "]"

    def process_result_value(self, value: str) -> list[float]:
        return [float(part) for part in value.strip("[]").split(",")]


type Embedding3 = Annotated[
    list[float],
    Vector3(),
    pgd.types.CustomType("vector(3)", extension=VECTOR_EXT),
]


class KnowledgeChunk(pgd.Table, schema="vec"):
    knowledge_chunk_id: pgd.Col[int] = pgd.pk()
    title: pgd.Col[str]
    embedding: pgd.Col[Embedding3]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Index(
                pgd.Index.col(cls.embedding, opclass="vector_cosine_ops"),
                using=HNSW_AM,
                with_={"m": 16, "ef_construction": 64},
            ),
        )


async def nearest_chunks(
    pool: pgd.Pool, query_vec: list[float], *, top_k: int = 3
) -> list[tuple[str, float]]:
    dist = KnowledgeChunk.embedding.op(COSINE_DIST, query_vec).alias("distance")
    return await pool.all(
        pgd.select(KnowledgeChunk)
        .columns(KnowledgeChunk.title, dist)
        .order_by(dist.asc())
        .limit(top_k)
    )
```
<!-- /dorm:test-code -->

Call `await pool.create_all(KnowledgeChunk)` (which runs `CREATE EXTENSION IF NOT EXISTS vector`, creates `vec.knowledge_chunk`, and builds the HNSW index), insert rows with `await pool.insert([...])`, and query nearest neighbors with `await nearest_chunks(pool, [0.9, 0.1, 0.0], top_k=3)`. Extension types (`ltree`, `citext`, PostGIS `geometry`, `vector`) are discovered lazily from `pg_catalog.pg_type` once per pool (including `oid`, `typarray`, and `typdelim` for non-comma array delimiters like PostGIS `:`), and extension-schema types declared via `pgd.Extension(..., schema="ext")` are automatically schema-qualified in DDL and casts.

---

## 3. Temporal `PERIOD` Foreign Keys & `EXCLUDE` Constraints

Enforce temporal referential integrity with `pgd.TemporalForeignKey` (referencing a `pgd.TemporalUnique` parent window — PostgreSQL rejects `ON DELETE RESTRICT` on `PERIOD` foreign keys, so `pgdorm` lints against `OnDelete.RESTRICT` at class-definition time and guides you to `OnDelete.NO_ACTION`, `CASCADE`, `SET_NULL`, `SET_DEFAULT`, or `pgd.SetNull(...)`). Pair it with general `pgd.Exclude` constraints and full `pgdorm.migrate` introspection (`pgdm.ExcludeSnapshot`, `pgdm.AddExclude`):

<!-- dorm:code extensions_and_jsonb#CabanaWindow -->
```python title="examples/extensions_and_jsonb.py · CabanaWindow"
class CabanaWindow(pgd.Table, schema=SCHEMA):
    cabana_window_id: pgd.Col[int] = pgd.pk()
    cabana_code: pgd.Col[str]
    during: pgd.Col[pgd.types.Range[date]]
    location: pgd.Col[pgd.types.Point | None] = pgd.col(default=None)
    bounds: pgd.Col[pgd.types.Box | None] = pgd.col(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.TemporalUnique(cls.cabana_code, cls.during),)
```
<!-- /dorm:code -->

<!-- dorm:code extensions_and_jsonb#CabanaHold -->
```python title="examples/extensions_and_jsonb.py · CabanaHold"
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
```
<!-- /dorm:code -->

<!-- dorm:code extensions_and_jsonb#temporal_fk_and_exclude -->
```python title="examples/extensions_and_jsonb.py · temporal_fk_and_exclude" hl_lines="15 29 42"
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
```
<!-- /dorm:code -->

---

## 4. Dedicated `__policies__`, `pgd.DualPool`, `pgd.RetryPolicy` & `tx.explain()`

- **Dedicated RLS hook:** Declare Row-Level Security policies inside `@classmethod def __policies__(cls) -> tuple[pgd.Policy, ...]` (inheritable from abstract base mixins, with `rls=False` opt-out). See **[Declarative RBAC & Row-Level Security](rbac-and-rls.md)**.
- **Transactional `EXPLAIN` & PgBouncer routing:** Inspect query plans inside an open transaction via `await tx.explain(...)` (savepoint-isolated, preserving active `local_settings` and `role`), configure retries cleanly with `pgd.RetryPolicy`, and pair transaction-pooled and direct connections behind PgBouncer with `pgd.DualPool` and `pgt.DualPoolStats`:

<!-- dorm:code extensions_and_jsonb#dual_pool_retry_and_tx_explain -->
```python title="examples/extensions_and_jsonb.py · dual_pool_retry_and_tx_explain" hl_lines="6 30"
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
```
<!-- /dorm:code -->

---

## 5. Logical Foreign Keys, Write-Once Immutability & Keyed Fixpoint Recursion

- **`pgd.logical_fk(...)`, client `public_id`, `immutable=True` & unary `-col`**: Link managed tables to `read_only=True` external tables without cross-schema physical FK DDL, preserve client-supplied UUIDs via `pgd.public_id(version=7, server_managed=False)`, guard write-once columns with `immutable=True` (auto-preserved during `on_conflict_do_update(..., by_name=True)`), and negate numeric expressions directly with `-col`:

<!-- dorm:code extensions_and_jsonb#LegacyCustomer -->
```python title="examples/extensions_and_jsonb.py · LegacyCustomer"
class LegacyCustomer(pgd.Table, schema=LEGACY_SCHEMA, read_only=True):
    legacy_customer_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[str]
```
<!-- /dorm:code -->

<!-- dorm:code extensions_and_jsonb#ExternalOrder -->
```python title="examples/extensions_and_jsonb.py · ExternalOrder"
class ExternalOrder(pgd.Table, schema=SCHEMA):
    external_order_id: pgd.Col[int] = pgd.pk()
    order_uuid: pgd.Col[UUID] = pgd.public_id(version=7, server_managed=False, default=pgd.UNSET)
    legacy_customer_id: pgd.Col[int] = pgd.logical_fk(
        LegacyCustomer.legacy_customer_id, immutable=True
    )
    origin_code: pgd.Col[str] = pgd.col(immutable=True)
    delta_cents: pgd.Col[int]
    notes: pgd.Col[str] = pgd.col(default=pgd.ServerDefault(sql="'initial'"))
```
<!-- /dorm:code -->

<!-- dorm:code extensions_and_jsonb#logical_fk_and_immutability -->
```python title="examples/extensions_and_jsonb.py · logical_fk_and_immutability" hl_lines="46 48"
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
```
<!-- /dorm:code -->

- **`tx.iterate_keyed()` & `Update.from_(Table.alias(...))`**: Run pure-SQL keyed fixpoint recursion (`USING KEY` semantics in a keyed `pg_temp` table with `temp=pgd.enums.OnCommit.DROP` for PgBouncer safety) paired with self-join `Update.from_(state.alias(...))` pointer-jumping until `rows_affected == 0`:

<!-- dorm:code extensions_and_jsonb#StageNodeRoot -->
```python title="examples/extensions_and_jsonb.py · StageNodeRoot"
class StageNodeRoot(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    node_id: pgd.Col[int] = pgd.pk()
    root_id: pgd.Col[int] = pgd.col()
```
<!-- /dorm:code -->

<!-- dorm:code extensions_and_jsonb#keyed_fixpoint_and_alias_dml -->
```python title="examples/extensions_and_jsonb.py · keyed_fixpoint_and_alias_dml" hl_lines="35"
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
            seed=pgd.insert(StageNodeRoot).values(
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
```
<!-- /dorm:code -->

---

## Live wire transcript

Expand the live PostgreSQL capture from `examples/extensions_and_jsonb.py`:

<!-- dorm:wire extensions_and_jsonb -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 37 statements in 22 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT guest_preference_id, guest_handle, bio, is_active, prefs_version, quiet_hours, prefs
FROM ext_jsonb.guest_preference
WHERE is_active AND quiet_hours
ORDER BY guest_handle ASC;
-- → 2 rows

-- ── round trip 2 ──
SELECT guest_preference_id, guest_handle, bio, is_active, prefs_version, quiet_hours, prefs
FROM ext_jsonb.guest_preference
WHERE prefs_version = $1
ORDER BY guest_handle ASC;
-- → 1 row

-- ── round trip 3 ──
SELECT guest_handle, ts_headline(cast($1 AS REGCONFIG), bio, plainto_tsquery(cast($2 AS REGCONFIG), $3)) AS snippet
FROM ext_jsonb.guest_preference
WHERE bio %> $4
ORDER BY bio <-> $5 ASC;
-- → 1 row

-- ── round trip 4 ──
SELECT gs.gs
FROM generate_series($1, $2) AS gs;
-- → 3 rows

-- ── round trip 5 ──
SELECT tag.tag
FROM unnest($1) AS tag;
-- → 2 rows

-- ── round trip 6 ──
INSERT INTO ext_jsonb.cabana_hold (cabana_code, during, confirmed)
VALUES ($1, $2, $3);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23P01

-- ── round trip 7 ──
INSERT INTO ext_jsonb.cabana_hold (cabana_code, during, confirmed)
VALUES ($1, $2, $3);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23503

-- ── round trip 8 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 1 row
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 9 · 10 statements pipelined ──
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6);
-- → 1 row
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_collation.collname, coll_ns.nspname AS coll_schema, type_ns.nspname AS type_schema
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 22 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 5 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 29 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 12 rows
SELECT pg_partitioned_table.partrelid, pg_partitioned_table.partstrat, pg_partitioned_table.partattrs, pg_get_partkeydef(pg_partitioned_table.partrelid)
FROM pg_catalog.pg_partitioned_table
JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
SELECT schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname = ANY($1);
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = cast($1 AS regclass) AND objoid = ANY($2);
SELECT pg_trigger.tgrelid, pg_trigger.tgname, pg_trigger.tgenabled, pg_trigger.tgtype, pg_trigger.tgfoid, pg_proc.proname, proc_ns.nspname AS proc_schema, pg_proc.prosrc
FROM pg_catalog.pg_trigger
JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
JOIN pg_catalog.pg_namespace AS trg_ns ON trg_tbl.relnamespace = trg_ns.oid
JOIN pg_catalog.pg_proc ON pg_trigger.tgfoid = pg_proc.oid
JOIN pg_catalog.pg_namespace AS proc_ns ON pg_proc.pronamespace = proc_ns.oid
WHERE trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2;
SELECT set_config($1, current_setting($2), $3);
-- → 1 row

-- ── round trip 10 ──
COMMIT;

-- ── round trip 11 · 2 statements pipelined ──
BEGIN ISOLATION LEVEL SERIALIZABLE;
SELECT count(*)
FROM ext_jsonb.guest_preference
WHERE is_active;
-- → 1 row

-- ── round trip 12 ──
COMMIT;

-- ── round trip 13 ──
SELECT legacy_customer_id, email
FROM ext_legacy.legacy_customer
ORDER BY legacy_customer_id ASC;
-- → 1 row

-- ── round trip 14 ──
INSERT INTO ext_jsonb.external_order (order_uuid, legacy_customer_id, origin_code, delta_cents, notes)
VALUES ($1, $2, $3, $4, $5)
RETURNING external_order_id, order_uuid, legacy_customer_id, origin_code, delta_cents, notes;
-- → 1 row

-- ── round trip 15 ──
SELECT legacy_customer.email, -external_order.delta_cents
FROM ext_jsonb.external_order
JOIN ext_legacy.legacy_customer USING (legacy_customer_id)
WHERE external_order.order_uuid = $1;
-- → 1 row

-- ── round trip 16 ──
INSERT INTO ext_jsonb.external_order (order_uuid, legacy_customer_id, origin_code, delta_cents, notes)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (order_uuid) DO UPDATE SET
  delta_cents = EXCLUDED.delta_cents,
  notes = EXCLUDED.notes
RETURNING external_order_id, order_uuid, legacy_customer_id, origin_code, delta_cents, notes;
-- → 1 row

-- ── round trip 17 · 4 statements pipelined ──
BEGIN;
CREATE TEMP TABLE IF NOT EXISTS stage_node_root (
  node_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  root_id BIGINT NOT NULL,

  CONSTRAINT pk__stage_node_root__node_id__vihmcy PRIMARY KEY (node_id)
) ON COMMIT DROP;
INSERT INTO pg_temp.stage_node_root (node_id, root_id)
SELECT u.c0, u.c1
FROM unnest($1, $2) WITH ORDINALITY AS u(c0, c1, ord)
ORDER BY u.ord;
-- → 5 affected
UPDATE pg_temp.stage_node_root
SET root_id = gp.root_id
FROM pg_temp.stage_node_root AS gp
WHERE stage_node_root.root_id = gp.node_id AND gp.root_id <> stage_node_root.root_id;
-- → 3 affected

-- ── round trip 18 ──
UPDATE pg_temp.stage_node_root
SET root_id = gp.root_id
FROM pg_temp.stage_node_root AS gp
WHERE stage_node_root.root_id = gp.node_id AND gp.root_id <> stage_node_root.root_id;
-- → 2 affected

-- ── round trip 19 ──
UPDATE pg_temp.stage_node_root
SET root_id = gp.root_id
FROM pg_temp.stage_node_root AS gp
WHERE stage_node_root.root_id = gp.node_id AND gp.root_id <> stage_node_root.root_id;

-- ── round trip 20 ──
SELECT count(*)
FROM pg_temp.stage_node_root;
-- → 1 row

-- ── round trip 21 ──
SELECT node_id, root_id
FROM pg_temp.stage_node_root
ORDER BY node_id ASC;
-- → 5 rows

-- ── round trip 22 ──
COMMIT;
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← RBAC & Row-Level Security](rbac-and-rls.md) | [Cloud & Managed Postgres →](cloud-postgres.md) |
<!-- /dorm:nav -->

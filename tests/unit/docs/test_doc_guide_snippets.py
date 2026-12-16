"""Unit-tested Python snippets embedded in guide, story, and adoption docs."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import typing as pgt
from tests.test_support.dorm import (
    Booking,
    BookingGuest,
    Guest,
    GuestReview,
    GuestReviewArchive,
    Payment,
    PaymentMethodType,
    Region,
    SpeciesType,
    Task,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# docs/guide/house-rules-and-errors.md (bad = negative tests; good = Dormitory tables)
# ---------------------------------------------------------------------------


def test_house_rules_table_name() -> None:
    with pytest.raises(pg.SchemaLintError):
        # --- doc:bad_table_name ---
        class _Users(
            pg.Table, name="users", schema="public"
        ):  # SchemaLintError: explicit name= is forbidden
            id: pg.Col[int] = pg.pk()

        # --- /doc:bad_table_name ---

    assert BookingGuest.__pg_table__ == "booking_guest"


def test_house_rules_pk_name() -> None:
    with pytest.raises(pg.SchemaLintError):
        # --- doc:bad_pk_name ---
        class _Guest(pg.Table, schema="public"):
            id: pg.Col[int] = pg.pk()  # SchemaLintError: expected guest_id

        # --- /doc:bad_pk_name ---

    assert Region.__pg_columns__["region_id"].primary_key


def test_house_rules_type_table_suffix() -> None:
    with pytest.raises(pg.SchemaLintError):
        # --- doc:bad_type_table_suffix ---
        class _BadRoomStatus(
            pg.TypeTable, schema="public"
        ):  # SchemaLintError: must end with 'Type'
            AVAILABLE = 1

        # --- /doc:bad_type_table_suffix ---

    assert SpeciesType.__pg_table__ == "species_type"


def test_house_rules_discriminator() -> None:
    with pytest.raises(pg.SchemaLintError):
        # --- doc:bad_discriminator ---
        class _Payment(pg.Table, schema="public"):
            payment_id: pg.Col[int] = pg.pk()
            kind: pg.Col[str] = pg.discriminator(PaymentMethodType)  # SchemaLintError

        # --- /doc:bad_discriminator ---

    assert Payment.__pg_columns__["payment_method_type_id"].discriminator is not None


def test_house_rules_ambiguous_join() -> None:
    with pytest.raises(pg.JoinLintError):
        # --- doc:bad_ambiguous_join ---
        # Both booking.primary_guest_id and booking_guest.guest_id reference guest
        pg.select(Booking).join(BookingGuest).join(Guest)  # JoinLintError: ambiguous FK path
        # --- /doc:bad_ambiguous_join ---

    # --- doc:good_ambiguous_join ---
    party = pg.select(Booking).join(BookingGuest).join(Guest, via=BookingGuest.guest_id)
    # --- /doc:good_ambiguous_join ---
    assert "JOIN desk.guest" in pg.compile(party).sql


def test_house_rules_unindexed_fk_join() -> None:
    with pytest.raises(pg.JoinLintError):
        pg.compile(pg.select(Guest).join(GuestReviewArchive))
    # --- doc:good_allow_seq_scan ---
    q = (
        pg.select(Guest)
        .join(GuestReviewArchive)
        .allow_seq_scan(reason="cold archive audit scans small archive batches intentionally")
    )
    # --- /doc:good_allow_seq_scan ---
    assert "JOIN desk.guest_review_archive" in pg.compile(q).sql


def test_house_rules_unsafe_dml() -> None:
    with pytest.raises(pg.UnsafeDmlError):
        # --- doc:bad_unsafe_dml ---
        pg.compile(pg.delete(GuestReviewArchive))  # UnsafeDmlError: full-table DELETE blocked
        # --- /doc:bad_unsafe_dml ---

    # --- doc:good_safe_dml ---
    # Scoped delete (almost always what you want):
    scoped = pg.delete(GuestReviewArchive).where(
        GuestReviewArchive.archived_at < pg.func("now", returns=datetime)
    )

    # Intentional full-table clear:
    full = pg.delete(GuestReviewArchive).allow_full_table(reason="archive moved to cold storage")
    # --- /doc:good_safe_dml ---
    assert "WHERE" in pg.compile(scoped).sql
    assert "DELETE FROM" in pg.compile(full).sql


def test_house_rules_write_cte() -> None:
    with pytest.raises(pg.QueryBuildError):
        # --- doc:bad_write_cte ---
        # Missing .returning(...) — outer query cannot reference columns from the CTE
        pg.cte("claimed", pg.update(Task).set(claimed_by="night-shift").where(Task.done.is_false()))
        # --- /doc:bad_write_cte ---

    # --- doc:good_write_cte ---
    claimed = pg.cte(
        "claimed",
        pg.update(Task)
        .set(claimed_by="night-shift")
        .where(Task.claimed_by.is_null() & Task.done.is_false())
        .returning(Task.task_id, Task.room_id),
    )
    # --- /doc:good_write_cte ---
    q = pg.with_(claimed, query=pg.select(claimed).columns(claimed[Task.task_id]))
    assert "WITH" in pg.compile(q).sql


async def _transfer_balance(tx: pg.Transaction, from_id: int, to_id: int, amount: int) -> None:
    _ = (tx, from_id, to_id, amount)


async def _retry_transaction_examples(
    pool: pg.Pool,
    from_id: int,
    to_id: int,
    amount: int,
) -> None:
    transfer_balance = _transfer_balance
    # --- doc:bad_raw_serializable_tx ---
    # Raw transaction without retry — crashes on transient 40001 / 40P01
    async with pool.transaction(isolation=pg.enums.IsolationLevel.SERIALIZABLE) as tx:
        await transfer_balance(tx, from_id, to_id, amount)
    # --- /doc:bad_raw_serializable_tx ---

    # --- doc:good_retry_transaction ---
    async def _step(tx: pg.Transaction) -> None:
        await transfer_balance(tx, from_id, to_id, amount)

    await pool.retry_transaction(
        _step, isolation=pg.enums.IsolationLevel.SERIALIZABLE, max_attempts=5
    )
    # --- /doc:good_retry_transaction ---


def test_house_rules_retry_helpers_defined() -> None:
    assert callable(_retry_transaction_examples)


# ---------------------------------------------------------------------------
# docs/guide/cloud-postgres.md (type-checked Pool.connect recipes)
# ---------------------------------------------------------------------------


async def _fetch_token() -> str:
    return "oauth-token"


async def _cloud_connection_recipes() -> None:
    fetch_databricks_pg_token = _fetch_token
    fetch_gcp_iam_token = _fetch_token
    fetch_entra_id_token = _fetch_token

    def rds_iam_token() -> str:
        return "iam-token"

    # --- doc:cloud_neon ---
    # Pooled serverless endpoint (`-pooler` hostname)
    pool = await pg.Pool.connect(
        "postgresql://user:pass@ep-cool-darkness-pooler.us-east-2.aws.neon.tech/neondb"
        "?sslmode=require&channel_binding=require",
        pool_mode=pg.enums.PoolMode.TRANSACTION,
    )
    # --- /doc:cloud_neon ---

    # --- doc:cloud_lakebase ---
    async def lakebase_oauth_token() -> str:
        # Call your Databricks SDK credential helper to mint a fresh OAuth token
        return await fetch_databricks_pg_token()

    pool = await pg.Pool.connect(
        "postgresql://service_principal@instance.database.azuredatabricks.net/app"
        "?sslmode=verify-full&sslrootcert=system",
        config=pg.PoolConfig(
            password=lakebase_oauth_token,
            max_lifetime=2700.0,  # recycle connections before 60-minute OAuth expiry
        ),
    )
    # --- /doc:cloud_lakebase ---

    # --- doc:cloud_aws_rds ---
    # Direct Aurora writer/reader failover with RDS Global CA bundle
    pool = await pg.Pool.connect(
        "postgresql://app_iam@writer.rds.amazonaws.com,reader.rds.amazonaws.com/dorm"
        "?sslmode=verify-full&sslrootcert=/etc/ssl/rds-global-bundle.pem"
        "&target_session_attrs=read-write&connect_timeout=5",
        config=pg.PoolConfig(
            password=rds_iam_token,
            max_lifetime=600.0,  # rotate before 15-minute IAM token TTL
        ),
    )

    # Behind AWS RDS Proxy: avoid backend pinning by disabling named prepared statements
    proxy_pool = await pg.Pool.connect(
        "postgresql://app_iam@dorm-proxy.proxy-abc.eu-central-1.rds.amazonaws.com/dorm"
        "?sslmode=verify-full&sslrootcert=/etc/ssl/rds-global-bundle.pem",
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
        config=pg.PoolConfig(password=rds_iam_token, max_lifetime=600.0),
    )
    # --- /doc:cloud_aws_rds ---

    # --- doc:cloud_gcp_proxy ---
    pool = await pg.Pool.connect(
        "postgresql://app_user:secret@/dorm?host=/cloudsql/my-proj:europe-west1:dorm-pg",
    )
    # --- /doc:cloud_gcp_proxy ---

    # --- doc:cloud_gcp_mtls ---
    pool = await pg.Pool.connect(
        "postgresql://app@10.20.0.5:5432/dorm"
        "?sslmode=verify-ca&sslrootcert=/certs/server-ca.pem"
        "&sslcert=/certs/client-cert.pem&sslkey=/certs/client-key.pem",
        config=pg.PoolConfig(password=fetch_gcp_iam_token, max_lifetime=2700.0),
    )
    # --- /doc:cloud_gcp_mtls ---

    # --- doc:cloud_azure ---
    pool = await pg.Pool.connect(
        "postgresql://app_aad@dorm.postgres.database.azure.com:5432/dorm"
        "?sslmode=verify-full&sslrootcert=system",
        pool_mode=pg.enums.PoolMode.TRANSACTION,  # when using built-in PgBouncer on port 6432
        config=pg.PoolConfig(password=fetch_entra_id_token, max_lifetime=2700.0),
    )
    # --- /doc:cloud_azure ---

    # --- doc:cloud_snowflake ---
    pool = await pg.Pool.connect(
        "postgresql://app_user:secret@host.snowflake.postgres.example:5432/app"
        "?sslmode=verify-full&sslrootcert=system&connect_timeout=10",
        pool_mode=pg.enums.PoolMode.DIRECT,  # switch to TRANSACTION on pooled endpoints
    )
    # --- /doc:cloud_snowflake ---

    # --- doc:cloud_supabase ---
    # Direct connection (port 5432): full session features + LISTEN/NOTIFY
    direct = await pg.Pool.connect(
        "postgresql://postgres:secret@db.projectref.supabase.co:5432/postgres"
        "?sslmode=verify-full&sslrootcert=system",
    )

    # Supavisor transaction pooler (port 6543)
    pooled = await pg.Pool.connect(
        "postgresql://postgres.projectref:secret@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"
        "?sslmode=require",
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    # --- /doc:cloud_supabase ---
    _ = (pool, proxy_pool, direct, pooled)


def test_cloud_connection_recipes_defined() -> None:
    assert callable(_cloud_connection_recipes)


# ---------------------------------------------------------------------------
# docs/story/03_bulk_insert_and_upsert.md & docs/story/10_pipelining_prepared_stream.md
# ---------------------------------------------------------------------------


async def _story_03_naive_loop(pool: pg.Pool, herd: list[Guest]) -> None:
    # --- doc:story03_gerald_loop ---
    for guest in herd:
        await pool.execute(pg.insert(Guest).values(guest))
    # --- /doc:story03_gerald_loop ---


async def _story_10_naive_tx(
    pool: pg.Pool,
    insert_booking: pgt.Insert[Guest],
    insert_charge: pgt.Insert[Guest],
) -> None:
    # --- doc:story10_gerald_tx ---
    async with pool.transaction() as tx:  # RTT 1: BEGIN
        b = await tx.one(insert_booking)  # RTT 2: INSERT booking
        c = await tx.one(insert_charge)  # RTT 3: INSERT charge
        # RTT 4: COMMIT
    # --- /doc:story10_gerald_tx ---
    _ = (b, c)


def test_story_10_prepare_snippet() -> None:
    # --- doc:story10_prepare ---
    FIND_GUEST_BY_EMAIL = pg.prepare(lambda email: pg.select(Guest).where(Guest.email == email))
    # --- /doc:story10_prepare ---
    bound = FIND_GUEST_BY_EMAIL.bind("jumbo@savanna.org")
    assert bound is not None


# ---------------------------------------------------------------------------
# Snippets for docs/guide/prepared-queries.md
# ---------------------------------------------------------------------------


# --- doc:prepared_adhoc_loop ---
async def adhoc_kiosk_tap(pool: pg.Pool, email: str) -> Guest:
    # Rebuilds the Python AST and compiles Rust SQL from scratch on every single tap!
    return await pool.one(pg.select(Guest).where(Guest.email == email))


# --- /doc:prepared_adhoc_loop ---


# --- doc:prepared_transaction_pooler ---
GUEST_BY_EMAIL = pg.prepare(pg.select(Guest).where(Guest.email == pg.param("email", str)))


async def kiosk_behind_pooler(dsn: str, email: str) -> Guest:
    # Transaction poolers (PgBouncer / RDS Proxy / Supavisor) disable server-side Parse caching,
    # yet pg.prepare() STILL skips Python AST + Rust SQL compilation on every request.
    pool = await pg.Pool.connect(
        dsn,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    try:
        return await pool.one(GUEST_BY_EMAIL.bind(email=email))
    finally:
        await pool.close()


# --- /doc:prepared_transaction_pooler ---


# --- doc:prepared_decision_dynamic ---
def build_optional_guest_search(*, email: str | None = None, limit: int = 50) -> pgt.Select[Guest]:
    # Optional filters change the SQL shape per request — keep dynamic queries ad-hoc.
    q = pg.select(Guest)
    if email is not None:
        q = q.where(Guest.email == email)
    return q.order_by(Guest.guest_id.asc()).limit(limit)


# --- /doc:prepared_decision_dynamic ---


def test_prepared_query_guide_snippets() -> None:
    assert callable(adhoc_kiosk_tap)
    assert callable(kiosk_behind_pooler)
    assert GUEST_BY_EMAIL.param_names == ("email",)
    assert "$1" in GUEST_BY_EMAIL.sql
    q_all = build_optional_guest_search()
    q_one = build_optional_guest_search(email="jumbo@savanna.org", limit=10)
    assert q_all is not q_one


# ---------------------------------------------------------------------------
# Snippets for docs/story/04_column_types_and_ddl.md (pg.CustomType)
# ---------------------------------------------------------------------------


# --- doc:story04_custom_type ---
type CaseInsensitiveEmail = Annotated[str, pg.CustomType(pg_type="citext")]
type WingPath = Annotated[str, pg.CustomType(pg_type="ltree")]


class DirectoryEntry(pg.Table, schema="public"):
    directory_entry_id: pg.Col[int] = pg.pk()
    email: pg.Col[CaseInsensitiveEmail] = pg.col(unique=True)
    wing_path: pg.Col[WingPath] = pg.col()


# --- /doc:story04_custom_type ---


def test_story04_custom_type_ddl() -> None:
    assert DirectoryEntry.email.pg_type == "custom:citext"
    assert DirectoryEntry.wing_path.pg_type == "custom:ltree"


# ---------------------------------------------------------------------------
# Snippets for docs/guide/production-apps.md (G4, G7, G8)
# ---------------------------------------------------------------------------


# --- doc:prod_fastapi_lifespan ---
from fastapi import Depends, FastAPI, Request  # noqa: E402 — standalone FastAPI doc snippet imports
from fastapi.responses import JSONResponse  # noqa: E402 — standalone FastAPI doc snippet imports


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    pool = await pg.Pool.connect("postgresql://postgres:dorm@localhost:5432/postgres")
    app.state.pool = pool
    try:
        yield
    finally:
        pool.drain()
        await pool.close()


def get_pool(request: Request) -> pg.Pool:
    pool: pg.Pool = request.app.state.pool
    return pool


type PoolDep = Annotated[pg.Pool, Depends(get_pool)]


def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.exception_handler(pg.NoResultError)
    async def _not_found(_req: Request, _exc: pg.NoResultError) -> JSONResponse:
        return JSONResponse({"detail": "Not found"}, status_code=404)

    @app.exception_handler(pg.UniqueViolationError)
    async def _conflict(_req: Request, exc: pg.UniqueViolationError) -> JSONResponse:
        return JSONResponse({"detail": exc.constraint or "Already exists"}, status_code=409)

    @app.exception_handler(pg.OptimisticLockError)
    async def _stale(_req: Request, _exc: pg.OptimisticLockError) -> JSONResponse:
        return JSONResponse({"detail": "Concurrent edit conflict"}, status_code=409)

    @app.exception_handler(pg.RetryablePgError)
    async def _retryable(_req: Request, _exc: pg.RetryablePgError) -> JSONResponse:
        return JSONResponse({"detail": "Transient database contention"}, status_code=503)

    @app.get("/healthz")
    async def healthz(pool: PoolDep) -> dict[str, object]:
        report = await pg.doctor(pool)
        return {"ok": report.ok, "open_conns": pool.stats().connections_open}

    @app.get("/tenants/{tenant_id}/guests/{guest_id}")
    async def get_tenant_guest(tenant_id: str, guest_id: int, pool: PoolDep) -> dict[str, object]:
        async with pool.transaction(local_settings={"app.tenant_id": tenant_id}) as tx:
            guest = await tx.one(pg.select(Guest).where(Guest.guest_id == guest_id))
            return {"guest_id": guest.guest_id, "email": guest.email}

    return app


# --- /doc:prod_fastapi_lifespan ---


# --- doc:prod_telemetry_hook ---
_LOG = logging.getLogger("pgdorm.wire")


class StructuredLogHook:
    """Implements pgt.TelemetryHook: emits one structured log record per wire Sync."""

    def on_flush(self, event: pgt.WireFlushInfo) -> None:
        tags = [s.op_tag for s in event.statements if s.op_tag]
        _LOG.info(
            "pg.flush stmts=%d wall_ms=%.2f tags=%s",
            len(event.statements),
            event.wall_us / 1000.0,
            tags,
        )


# Attach at connect time or later:
# pool = await pg.Pool.connect(dsn, telemetry=StructuredLogHook())
# pool.set_telemetry(StructuredLogHook())
# --- /doc:prod_telemetry_hook ---


# --- doc:prod_read_replica ---
async def connect_primary_and_replica(
    writer_dsn: str, replica_dsn: str
) -> tuple[pg.Pool, pgt.ReadPool]:
    writer = await pg.Pool.connect(writer_dsn)
    reader = await pgt.ReadPool.connect(replica_dsn)
    return writer, reader


# --- /doc:prod_read_replica ---


def test_production_app_guide_snippets() -> None:
    app = create_app()
    assert app.title == "FastAPI"
    hook = StructuredLogHook()
    assert isinstance(hook, pgt.TelemetryHook)
    assert callable(connect_primary_and_replica)


# ---------------------------------------------------------------------------
# Snippets for docs/guide/porting-existing-apps.md & docs/assimilation/index.md
# ---------------------------------------------------------------------------


# --- doc:port_sync_bridge ---
def run_in_sync_job[T](coro: Coroutine[object, object, T]) -> T:
    """Bridge one-off Celery tasks, management commands, or CLI scripts into async pgdorm."""
    return asyncio.run(coro)


# --- /doc:port_sync_bridge ---


# --- doc:port_slotted_models ---
@dataclass(frozen=True, kw_only=True, slots=True)
class ReviewBrief:
    guest_review_id: int
    title: str


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestWithReviews:
    guest_id: int
    email: str
    reviews: list[ReviewBrief]


async def load_guests_with_reviews(pool: pg.Pool) -> list[GuestWithReviews]:
    # Replaces `guest.reviews` lazy attributes: 1 RTT total, zero N+1, zero __dict__.
    return await pool.all(
        pg.select(Guest)
        .include(GuestReview, alias="reviews", order_by=(GuestReview.guest_review_id.asc(),))
        .order_by(Guest.guest_id.asc())
        .into(GuestWithReviews)
    )


# --- /doc:port_slotted_models ---


# --- doc:adopt_existing_database ---
DESK_SCHEMA = pg.Registry(Guest, GuestReview)


async def adopt_existing_database(dsn: str) -> None:
    """Baseline a dedicated pgdorm schema alongside untouched existing schemas."""
    async with await pg.Pool.connect(dsn) as pool:
        await pgm.baseline_schema(pool, DESK_SCHEMA, schema="desk", title="baseline_desk")
        drift = await pgm.check_drift(pool, tables=DESK_SCHEMA, schema="desk")
        assert drift.in_sync


# --- /doc:adopt_existing_database ---


def test_porting_guide_snippets() -> None:
    async def _one() -> int:
        return 1

    assert run_in_sync_job(_one()) == 1
    assert callable(load_guests_with_reviews)
    assert callable(adopt_existing_database)


# ---------------------------------------------------------------------------
# Snippets for docs/guide/rbac-and-rls.md, house-rules, migrations-quickstart, prepared-queries
# ---------------------------------------------------------------------------

# --- doc:prod_fastapi_scoped_role ---
APP_ROLE = pg.Role("app_user").grant(pg.Grant.tables("desk"))
TENANT_ID = pg.setting("app.tenant_id", int)


def get_scoped_db(request: Request, pool: PoolDep) -> pg.ScopedPool:
    tenant_id = int(request.headers["x-tenant-id"])
    return pool.as_role(APP_ROLE, local_settings={TENANT_ID: tenant_id})


type ScopedDbDep = Annotated[pg.ScopedPool, Depends(get_scoped_db)]


def create_scoped_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.get("/guests")
    async def list_guests(db: ScopedDbDep) -> list[str]:
        # Fuses BEGIN READ ONLY + set_config('role' + tenant) + SELECT + COMMIT in 1 RTT.
        return await db.read_only().scalars(pg.select(Guest).columns(Guest.email))

    return app


# --- /doc:prod_fastapi_scoped_role ---


def test_rbac_scoped_fastapi_snippet() -> None:
    scoped_app = create_scoped_app()
    assert scoped_app.title == "FastAPI"


def test_house_rules_unreferenced_id() -> None:
    with pytest.raises(pg.SchemaLintError, match="unreferenced"):  # noqa: PT012 — doc snippet & archmap [test_local_tables] require table inside pytest.raises
        # --- doc:bad_unreferenced_id ---
        class UnlinkedCharge(pg.Table, schema="desk"):
            unlinked_charge_id: pg.Col[int] = pg.pk()
            booking_id: pg.Col[int] = pg.col()  # SchemaLintError: matches Booking.booking_id PK!

        pg.Registry(Booking, UnlinkedCharge).freeze()
        # --- /doc:bad_unreferenced_id ---


# --- doc:mig_app_programmatic ---
APP_SCHEMA = pg.Registry(Region, Guest, GuestReview)
MIGRATION_APP = pgm.MigrationApp(APP_SCHEMA)


async def sync_and_verify(pool: pg.Pool) -> None:
    plan = await MIGRATION_APP.plan(pool, title="preview")
    if not plan.is_empty:
        await MIGRATION_APP.sync(pool, title="local_dev_sync")
    drift = await MIGRATION_APP.check_drift(pool)
    assert drift.in_sync


# --- /doc:mig_app_programmatic ---


def test_migration_app_programmatic_snippet() -> None:
    assert MIGRATION_APP.schemas == ("core", "desk")
    assert callable(sync_and_verify)


# --- doc:query_ergonomics_showcase ---
@dataclass(frozen=True, kw_only=True, slots=True)
class GuestSpeciesReviewsDto:
    guest_id: int
    species_type_id: SpeciesType  # Hydrates directly as the SpeciesType IntEnum member
    reviews: list[ReviewBrief]


async def query_ergonomics_examples(pool: pg.Pool, guest_id: int) -> list[GuestSpeciesReviewsDto]:
    # 1. Single-column scalar list (`pool.scalars`, `tx.scalars`, `PipeHandle.scalars`)
    _emails: list[str] = await pool.scalars(
        pg.select(Guest)
        .columns(Guest.email)
        .where(Guest.reinforced_floor & ~Guest.marketing_opt_in)
    )

    # 2. Positional pg.Range(lower, upper), scalar .contains(date), pg.lit(None), & currval in SET
    _stay_filter = Booking.stay.contains(date(2026, 7, 15))
    _stay_range = pg.Range(date(2026, 7, 1), date(2026, 7, 31))
    _clear_phone = pg.update(Guest).set(phone=pg.lit(None)).where(Guest.guest_id == guest_id)
    _relink_booking = (
        pg.update(Booking)
        .set(primary_guest_id=pg.currval(Guest.guest_id))
        .where(Booking.booking_id == 1)
    )

    # 3. Compose .columns(...) + .include(...) + .into(Dto) with IntEnum hydration
    q = (
        pg.select(Guest)
        .columns(Guest.guest_id, Guest.species_type_id)
        .include(GuestReview, alias="reviews", order_by=(GuestReview.guest_review_id.asc(),))
        .where(Guest.guest_id == guest_id)
        .into(GuestSpeciesReviewsDto)
    )
    _ = (_emails, _stay_filter, _stay_range, _clear_phone, _relink_booking)
    return await pool.all(q)


# --- /doc:query_ergonomics_showcase ---


def test_query_ergonomics_snippet() -> None:
    assert callable(query_ergonomics_examples)
    q = (
        pg.select(Guest)
        .columns(Guest.guest_id, Guest.species_type_id)
        .include(GuestReview, alias="reviews", order_by=(GuestReview.guest_review_id.asc(),))
        .into(GuestSpeciesReviewsDto)
    )
    compiled = pg.compile(q)
    assert "species_type_id" in compiled.sql
    upd = pg.compile(
        pg.update(Booking)
        .set(primary_guest_id=pg.currval(Guest.guest_id))
        .where(Booking.booking_id == 1)
    )
    assert "currval" in upd.sql
    clr = pg.compile(pg.update(Guest).set(phone=pg.lit(None)).where(Guest.guest_id == 1))
    assert "NULL" in clr.sql

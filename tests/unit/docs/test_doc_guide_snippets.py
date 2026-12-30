"""Unit-tested Python snippets embedded in guide and story docs."""

import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, Request

import pgdorm as pgd
from pgdorm import typing as pgt
from tests.test_support.dorm import (
    Booking,
    BookingGuest,
    Guest,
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
    with pytest.raises(pgd.errors.SchemaLintError):
        # --- doc:bad_table_name ---
        class _Users(
            pgd.Table, name="users", schema="public"
        ):  # SchemaLintError: explicit name= is forbidden
            id: pgd.Col[int] = pgd.pk()

        # --- /doc:bad_table_name ---

    assert BookingGuest.__pg_table__ == "booking_guest"


def test_house_rules_pk_name() -> None:
    with pytest.raises(pgd.errors.SchemaLintError):
        # --- doc:bad_pk_name ---
        class _Guest(pgd.Table, schema="public"):
            id: pgd.Col[int] = pgd.pk()  # SchemaLintError: expected guest_id

        # --- /doc:bad_pk_name ---

    assert Region.__pg_columns__["region_id"].primary_key


def test_house_rules_type_table_suffix() -> None:
    with pytest.raises(pgd.errors.SchemaLintError):
        # --- doc:bad_type_table_suffix ---
        class _BadRoomStatus(
            pgd.TypeTable, schema="public"
        ):  # SchemaLintError: must end with 'Type'
            AVAILABLE = 1

        # --- /doc:bad_type_table_suffix ---

    assert SpeciesType.__pg_table__ == "species_type"


def test_house_rules_discriminator() -> None:
    with pytest.raises(pgd.errors.SchemaLintError):
        # --- doc:bad_discriminator ---
        class _Payment(pgd.Table, schema="public"):
            payment_id: pgd.Col[int] = pgd.pk()
            kind: pgd.Col[str] = pgd.discriminator(PaymentMethodType)  # SchemaLintError

        # --- /doc:bad_discriminator ---

    assert Payment.__pg_columns__["payment_method_type_id"].discriminator is not None


def test_house_rules_ambiguous_join() -> None:
    with pytest.raises(pgd.errors.JoinLintError):
        # --- doc:bad_ambiguous_join ---
        # Both booking.primary_guest_id and booking_guest.guest_id reference guest
        pgd.select(Booking).join(BookingGuest).join(Guest)  # JoinLintError: ambiguous FK path
        # --- /doc:bad_ambiguous_join ---

    # --- doc:good_ambiguous_join ---
    party = pgd.select(Booking).join(BookingGuest).join(Guest, via=BookingGuest.guest_id)
    # --- /doc:good_ambiguous_join ---
    assert "JOIN desk.guest" in pgd.compile(party).sql


def test_house_rules_unindexed_fk_join() -> None:
    with pytest.raises(pgd.errors.JoinLintError):
        pgd.compile(pgd.select(Guest).join(GuestReviewArchive))
    # --- doc:good_allow_seq_scan ---
    q = (
        pgd.select(Guest)
        .join(GuestReviewArchive)
        .allow_seq_scan(reason="cold archive audit scans small archive batches intentionally")
    )
    # --- /doc:good_allow_seq_scan ---
    assert "JOIN desk.guest_review_archive" in pgd.compile(q).sql


def test_house_rules_unsafe_dml() -> None:
    with pytest.raises(pgd.errors.UnsafeDmlError):
        # --- doc:bad_unsafe_dml ---
        pgd.compile(pgd.delete(GuestReviewArchive))  # UnsafeDmlError: full-table DELETE blocked
        # --- /doc:bad_unsafe_dml ---

    # --- doc:good_safe_dml ---
    # Scoped delete (almost always what you want):
    scoped = pgd.delete(GuestReviewArchive).where(
        GuestReviewArchive.archived_at < pgd.func("now", returns=datetime)
    )

    # Intentional full-table clear:
    full = pgd.delete(GuestReviewArchive).allow_full_table(reason="archive moved to cold storage")
    # --- /doc:good_safe_dml ---
    assert "WHERE" in pgd.compile(scoped).sql
    assert "DELETE FROM" in pgd.compile(full).sql


def test_house_rules_write_cte() -> None:
    with pytest.raises(pgd.errors.QueryBuildError):
        # --- doc:bad_write_cte ---
        # Missing .returning(...) — outer query cannot reference columns from the CTE
        pgd.cte(
            "claimed", pgd.update(Task).set(claimed_by="night-shift").where(Task.done.is_false())
        )
        # --- /doc:bad_write_cte ---

    # --- doc:good_write_cte ---
    claimed = pgd.cte(
        "claimed",
        pgd.update(Task)
        .set(claimed_by="night-shift")
        .where(Task.claimed_by.is_null() & Task.done.is_false())
        .returning(Task.task_id, Task.room_id),
    )
    # --- /doc:good_write_cte ---
    q = pgd.with_(claimed, query=pgd.select(claimed).columns(claimed[Task.task_id]))
    assert "WITH" in pgd.compile(q).sql


async def _transfer_balance(tx: pgd.Transaction, from_id: int, to_id: int, amount: int) -> None:
    _ = (tx, from_id, to_id, amount)


async def _retry_transaction_examples(
    pool: pgd.Pool,
    from_id: int,
    to_id: int,
    amount: int,
) -> None:
    transfer_balance = _transfer_balance
    # --- doc:bad_raw_serializable_tx ---
    # Raw transaction without retry — crashes on transient 40001 / 40P01
    async with pool.transaction(
        pgd.TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE)
    ) as tx:
        await transfer_balance(tx, from_id, to_id, amount)
    # --- /doc:bad_raw_serializable_tx ---

    # --- doc:good_retry_transaction ---
    async def _step(tx: pgd.Transaction) -> None:
        await transfer_balance(tx, from_id, to_id, amount)

    await pool.retry_transaction(
        _step,
        options=pgd.TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE),
        retry=pgd.RetryPolicy(max_attempts=5),
    )
    # --- /doc:good_retry_transaction ---


def test_house_rules_retry_helpers_defined() -> None:
    assert callable(_retry_transaction_examples)


@pytest.mark.negative_guardrail
def test_house_rules_unreferenced_id() -> None:
    def _build() -> None:
        # --- doc:bad_unreferenced_id ---
        class UnlinkedCharge(pgd.Table, schema="desk"):
            unlinked_charge_id: pgd.Col[int] = pgd.pk()
            booking_id: pgd.Col[int] = pgd.col()  # SchemaLintError: matches Booking.booking_id PK!

        pgd.Registry(Booking, UnlinkedCharge).freeze()
        # --- /doc:bad_unreferenced_id ---

    with pytest.raises(pgd.errors.SchemaLintError, match="unreferenced"):
        _build()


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
    pool = await pgd.Pool.connect(
        "postgresql://user:pass@ep-cool-darkness-pooler.us-east-2.aws.neon.tech/neondb"
        "?sslmode=require&channel_binding=require",
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
    )
    # --- /doc:cloud_neon ---

    # --- doc:cloud_lakebase ---
    async def lakebase_oauth_token() -> str:
        # Call your Databricks SDK credential helper to mint a fresh OAuth token
        return await fetch_databricks_pg_token()

    pool = await pgd.Pool.connect(
        "postgresql://service_principal@instance.database.azuredatabricks.net/app"
        "?sslmode=verify-full&sslrootcert=system",
        config=pgd.PoolConfig(
            password=lakebase_oauth_token,
            max_lifetime=2700.0,  # recycle connections before 60-minute OAuth expiry
        ),
    )
    # --- /doc:cloud_lakebase ---

    # --- doc:cloud_aws_rds ---
    # Direct Aurora writer/reader failover with RDS Global CA bundle
    pool = await pgd.Pool.connect(
        "postgresql://app_iam@writer.rds.amazonaws.com,reader.rds.amazonaws.com/dorm"
        "?sslmode=verify-full&sslrootcert=/etc/ssl/rds-global-bundle.pem"
        "&target_session_attrs=read-write&connect_timeout=5",
        config=pgd.PoolConfig(
            password=rds_iam_token,
            max_lifetime=600.0,  # rotate before 15-minute IAM token TTL
        ),
    )

    # Behind AWS RDS Proxy: avoid backend pinning by disabling named prepared statements
    proxy_pool = await pgd.Pool.connect(
        "postgresql://app_iam@dorm-proxy.proxy-abc.eu-central-1.rds.amazonaws.com/dorm"
        "?sslmode=verify-full&sslrootcert=/etc/ssl/rds-global-bundle.pem",
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
        config=pgd.PoolConfig(password=rds_iam_token, max_lifetime=600.0),
    )
    # --- /doc:cloud_aws_rds ---

    # --- doc:cloud_gcp_proxy ---
    pool = await pgd.Pool.connect(
        "postgresql://app_user:secret@/dorm?host=/cloudsql/my-proj:europe-west1:dorm-pg",
    )
    # --- /doc:cloud_gcp_proxy ---

    # --- doc:cloud_gcp_mtls ---
    pool = await pgd.Pool.connect(
        "postgresql://app@10.20.0.5:5432/dorm"
        "?sslmode=verify-ca&sslrootcert=/certs/server-ca.pem"
        "&sslcert=/certs/client-cert.pem&sslkey=/certs/client-key.pem",
        config=pgd.PoolConfig(password=fetch_gcp_iam_token, max_lifetime=2700.0),
    )
    # --- /doc:cloud_gcp_mtls ---

    # --- doc:cloud_azure ---
    pool = await pgd.Pool.connect(
        "postgresql://app_aad@dorm.postgres.database.azure.com:5432/dorm"
        "?sslmode=verify-full&sslrootcert=system",
        pool_mode=pgd.enums.PoolMode.TRANSACTION,  # when using built-in PgBouncer on port 6432
        config=pgd.PoolConfig(password=fetch_entra_id_token, max_lifetime=2700.0),
    )
    # --- /doc:cloud_azure ---

    # --- doc:cloud_snowflake ---
    pool = await pgd.Pool.connect(
        "postgresql://app_user:secret@host.snowflake.postgres.example:5432/app"
        "?sslmode=verify-full&sslrootcert=system&connect_timeout=10",
        pool_mode=pgd.enums.PoolMode.DIRECT,  # switch to TRANSACTION on pooled endpoints
    )
    # --- /doc:cloud_snowflake ---

    # --- doc:cloud_supabase ---
    # Direct connection (port 5432): full session features + LISTEN/NOTIFY
    direct = await pgd.Pool.connect(
        "postgresql://postgres:secret@db.projectref.supabase.co:5432/postgres"
        "?sslmode=verify-full&sslrootcert=system",
    )

    # Supavisor transaction pooler (port 6543)
    pooled = await pgd.Pool.connect(
        "postgresql://postgres.projectref:secret@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"
        "?sslmode=require",
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    # --- /doc:cloud_supabase ---

    # --- doc:cloud_oauth_bearer ---
    async def oauth_bearer_password() -> str:
        return await fetch_databricks_pg_token()

    # Native libpq 18+ OAuth DSN keywords (oauth_issuer / oauth_client_id / oauth_scope)
    # or rotating short-lived bearer tokens via async PoolConfig(password=...).
    oauth_pool = await pgd.Pool.connect(
        "postgresql://app_service@db.cloud.internal:5432/dorm"
        "?sslmode=verify-full&sslrootcert=system"
        "&oauth_issuer=https://idp.cloud.internal&oauth_client_id=dorm-app",
        config=pgd.PoolConfig(
            password=oauth_bearer_password,
            max_lifetime=2700.0,
        ),
    )
    # --- /doc:cloud_oauth_bearer ---
    _ = (pool, proxy_pool, direct, pooled, oauth_pool)


def test_cloud_connection_recipes_defined() -> None:
    assert callable(_cloud_connection_recipes)


# ---------------------------------------------------------------------------
# Snippets for docs/story/04_column_types_and_ddl.md (pg.CustomType)
# ---------------------------------------------------------------------------


# --- doc:story04_custom_type ---
type CaseInsensitiveEmail = Annotated[str, pgd.types.CustomType(pg_type="citext")]
type WingPath = Annotated[str, pgd.types.CustomType(pg_type="ltree")]


class DirectoryEntry(pgd.Table, schema="public"):
    directory_entry_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[CaseInsensitiveEmail] = pgd.col(unique=True)
    wing_path: pgd.Col[WingPath] = pgd.col()


# --- /doc:story04_custom_type ---


def test_story04_custom_type_ddl() -> None:
    assert DirectoryEntry.email.pg_type == "custom:citext"
    assert DirectoryEntry.wing_path.pg_type == "custom:ltree"


# ---------------------------------------------------------------------------
# Snippets for docs/guide/production-apps.md & docs/guide/rbac-and-rls.md
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    pool = await pgd.Pool.connect("postgresql://postgres:dorm@localhost:5432/postgres")
    app.state.pool = pool
    try:
        yield
    finally:
        pool.drain()
        await pool.close()


def get_pool(request: Request) -> pgd.Pool:
    pool: pgd.Pool = request.app.state.pool
    return pool


type PoolDep = Annotated[pgd.Pool, Depends(get_pool)]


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
) -> tuple[pgd.Pool, pgt.ReadPool]:
    writer = await pgd.Pool.connect(writer_dsn)
    reader = await pgt.ReadPool.connect(replica_dsn)
    return writer, reader


# --- /doc:prod_read_replica ---


def test_production_app_guide_snippets() -> None:
    hook = StructuredLogHook()
    assert isinstance(hook, pgt.TelemetryHook)
    assert callable(connect_primary_and_replica)


# --- doc:prod_fastapi_scoped_role ---
TENANT_ID = pgd.setting("app.tenant_id", int)
APP_ROLE = pgd.Role("app_user", required_settings=(TENANT_ID,))


def get_verified_tenant_id(request: Request) -> int:
    # Populate `request.state.auth_tenant_id` in your JWT/session auth middleware —
    # never trust raw client headers like `x-tenant-id`.
    tenant_id = request.state.auth_tenant_id
    assert isinstance(tenant_id, int)
    return tenant_id


def get_scoped_db(
    pool: PoolDep,
    tenant_id: Annotated[int, Depends(get_verified_tenant_id)],
) -> pgd.ScopedPool:
    return pool.as_role(APP_ROLE, local_settings={TENANT_ID: tenant_id})


type ScopedDbDep = Annotated[pgd.ScopedPool, Depends(get_scoped_db)]


def create_scoped_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.get("/guests")
    async def list_guests(db: ScopedDbDep) -> list[str]:
        # Fuses BEGIN READ ONLY + set_config('role' + tenant) + SELECT + COMMIT in 1 RTT.
        return await db.read_only().scalars(pgd.select(Guest).columns(Guest.email))

    return app


# --- /doc:prod_fastapi_scoped_role ---


def test_rbac_scoped_fastapi_snippet() -> None:
    scoped_app = create_scoped_app()
    assert scoped_app.title == "FastAPI"


def test_default_filter_soft_delete_guide_semantics() -> None:
    from tests.test_support.model_fixtures import SoftDeleteNote, manage_soft_deleted_notes

    assert callable(manage_soft_deleted_notes)
    scoped_select = pgd.compile(pgd.select(SoftDeleteNote)).sql
    unfiltered_select = pgd.compile(pgd.select(SoftDeleteNote).unfiltered(reason="admin_audit")).sql
    scoped_update = pgd.compile(
        pgd.update(SoftDeleteNote)
        .where(SoftDeleteNote.soft_delete_note_id == 1)
        .set(deleted_at=pgd.fn.now())
    ).sql
    scoped_delete = pgd.compile(
        pgd.delete(SoftDeleteNote).where(SoftDeleteNote.soft_delete_note_id == 1)
    ).sql
    assert "deleted_at IS NULL" in scoped_select
    assert "deleted_at IS NULL" not in unfiltered_select
    assert "deleted_at IS NULL" in scoped_update
    assert "deleted_at IS NULL" in scoped_delete


# --- doc:retry_connection_lost ---
async def run_with_reconnect_retry[T](op: Callable[[], Awaitable[T]]) -> T:
    for attempt in range(3):
        try:
            return await op()
        except pgd.errors.OutcomeUnknownError:
            # COMMIT was already on the wire; inspect database state before deciding to retry.
            raise
        except pgd.errors.ConnectionLostError, pgd.errors.PoolTimeoutError:
            if attempt == 2:
                raise
    raise AssertionError("unreachable")


# --- /doc:retry_connection_lost ---


async def test_retry_connection_lost_snippet() -> None:
    calls = 0

    async def _flaky_read() -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise pgd.errors.WireTransportError("connection reset")
        return "ok"

    assert await run_with_reconnect_retry(_flaky_read) == "ok"
    assert calls == 2

    async def _ambiguous_commit() -> str:
        raise pgd.errors.OutcomeUnknownError("dropped after COMMIT")

    with pytest.raises(pgd.errors.OutcomeUnknownError):
        await run_with_reconnect_retry(_ambiguous_commit)

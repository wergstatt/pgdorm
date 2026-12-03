"""Unit-tested Python snippets embedded in guide, story, and assimilation docs."""

import asyncio
import logging
import subprocess
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from typing import Annotated, Protocol

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Shared domain models for house-rules-and-errors.md snippets
# ---------------------------------------------------------------------------


class _RoomStatus(IntEnum):
    AVAILABLE = 1
    OCCUPIED = 2


class PaymentMethod(IntEnum):
    CARD = 1
    TRANSFER = 2
    VOUCHER = 3


class PaymentMethodType(pg.TypeTable, enum=PaymentMethod):
    payment_method_type_id: pg.Col[PaymentMethod] = pg.pk()


class Guest(pg.Table):
    guest_id: pg.Col[int] = pg.pk()
    email: pg.Col[str] = pg.col()


class GuestMessage(pg.Table):
    guest_message_id: pg.Col[int] = pg.pk()
    sender_guest_id: pg.Col[int] = pg.fk(Guest.guest_id)
    recipient_guest_id: pg.Col[int] = pg.fk(Guest.guest_id)


class Order(pg.Table):
    order_id: pg.Col[int] = pg.pk()


class LegacyNote(pg.Table):
    auto_index_fk = False
    legacy_note_id: pg.Col[int] = pg.pk()
    order_id: pg.Col[int] = pg.fk(Order.order_id)


class SessionToken(pg.Table):
    session_token_id: pg.Col[int] = pg.pk()
    expired_at: pg.Col[datetime] = pg.col()


class CleaningJob(pg.Table):
    cleaning_job_id: pg.Col[int] = pg.pk()
    room_id: pg.Col[int] = pg.col()
    status: pg.Col[int] = pg.col()


# ---------------------------------------------------------------------------
# docs/guide/house-rules-and-errors.md
# ---------------------------------------------------------------------------


def test_house_rules_table_name() -> None:
    with pytest.raises(pg.SchemaLintError):
        # --- doc:bad_table_name ---
        class _Users(pg.Table, name="users"):  # SchemaLintError: explicit name= is forbidden
            id: pg.Col[int] = pg.pk()

        # --- /doc:bad_table_name ---

    # --- doc:good_table_name ---
    class User(pg.Table):
        user_id: pg.Col[int] = pg.pk()

    # --- /doc:good_table_name ---
    assert User.__pg_table__ == "user"


def test_house_rules_pk_name() -> None:
    with pytest.raises(pg.SchemaLintError):
        # --- doc:bad_pk_name ---
        class _Guest(pg.Table):
            id: pg.Col[int] = pg.pk()  # SchemaLintError: expected guest_id

        # --- /doc:bad_pk_name ---

    # --- doc:good_pk_name ---
    class Guest(pg.Table):
        guest_id: pg.Col[int] = pg.pk()

    # Legacy bind exception only:
    class LegacyGuest(pg.Table, strict_pk=False):
        id: pg.Col[int] = pg.pk()

    # --- /doc:good_pk_name ---
    assert Guest.__pg_table__ == "guest"
    assert LegacyGuest.__pg_table__ == "legacy_guest"


def test_house_rules_type_table_suffix() -> None:
    with pytest.raises(pg.SchemaLintError):
        # --- doc:bad_type_table_suffix ---
        class _BadRoomStatus(
            pg.TypeTable, enum=_RoomStatus
        ):  # SchemaLintError: must end with 'Type'
            pass

        # --- /doc:bad_type_table_suffix ---

    # --- doc:good_type_table_suffix ---
    class RoomStatus(IntEnum):
        AVAILABLE = 1
        OCCUPIED = 2

    class RoomStatusType(pg.TypeTable, enum=RoomStatus):
        room_status_type_id: pg.Col[RoomStatus] = pg.pk()

    # --- /doc:good_type_table_suffix ---
    assert RoomStatusType.__pg_table__ == "room_status_type"


def test_house_rules_discriminator() -> None:
    with pytest.raises(pg.SchemaLintError):
        # --- doc:bad_discriminator ---
        class _Payment(pg.Table):
            payment_id: pg.Col[int] = pg.pk()
            kind: pg.Col[str] = pg.discriminator(
                PaymentMethodType.payment_method_type_id
            )  # SchemaLintError

        # --- /doc:bad_discriminator ---

    # --- doc:good_discriminator ---
    class Payment(pg.Table):
        payment_id: pg.Col[int] = pg.pk()
        payment_method_id: pg.Col[PaymentMethod] = pg.discriminator(
            PaymentMethodType.payment_method_type_id
        )

    # --- /doc:good_discriminator ---
    assert Payment.__pg_table__ == "payment"


def test_house_rules_ambiguous_join() -> None:
    with pytest.raises(pg.JoinLintError):
        # --- doc:bad_ambiguous_join ---
        # GuestMessage has both sender_guest_id and recipient_guest_id -> Guest
        pg.select(GuestMessage).join(Guest)  # JoinLintError: ambiguous FK path
        # --- /doc:bad_ambiguous_join ---

    # --- doc:good_ambiguous_join ---
    q = pg.select(GuestMessage).join(Guest, on=GuestMessage.sender_guest_id == Guest.guest_id)
    # --- /doc:good_ambiguous_join ---
    assert "JOIN" in pg.compile(q).sql


def test_house_rules_unindexed_fk_join() -> None:
    # --- doc:good_allow_seq_scan ---
    q = (
        pg.select(Order)
        .join(LegacyNote, on=LegacyNote.order_id == Order.order_id)
        .allow_seq_scan(reason="legacy_note has <200 lookup rows")
    )
    # --- /doc:good_allow_seq_scan ---
    assert "JOIN" in pg.compile(q).sql


def test_house_rules_unsafe_dml() -> None:
    with pytest.raises(pg.UnsafeDmlError):
        # --- doc:bad_unsafe_dml ---
        pg.compile(pg.delete(SessionToken))  # UnsafeDmlError: full-table DELETE blocked
        # --- /doc:bad_unsafe_dml ---

    # --- doc:good_safe_dml ---
    # Scoped delete (almost always what you want):
    scoped = pg.delete(SessionToken).where(SessionToken.expired_at < pg.func("now"))

    # Intentional full-table clear:
    full = pg.delete(SessionToken).allow_full_table(reason="nightly staging reset")
    # --- /doc:good_safe_dml ---
    assert "WHERE" in pg.compile(scoped).sql
    assert "DELETE FROM" in pg.compile(full).sql


def test_house_rules_write_cte() -> None:
    with pytest.raises(pg.QueryBuildError):
        # --- doc:bad_write_cte ---
        # Missing .returning(...) — outer query cannot reference columns from the CTE
        pg.cte("claimed", pg.update(CleaningJob).set(status=2).where(CleaningJob.status == 1))
        # --- /doc:bad_write_cte ---

    # --- doc:good_write_cte ---
    claimed = pg.cte(
        "claimed",
        pg.update(CleaningJob)
        .set(status=2)
        .where(CleaningJob.status == 1)
        .returning(CleaningJob.cleaning_job_id, CleaningJob.room_id),
    )
    # --- /doc:good_write_cte ---
    q = pg.with_(claimed, query=pg.select(claimed))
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
        password=lakebase_oauth_token,
        max_lifetime=2700.0,  # recycle connections before 60-minute OAuth expiry
    )
    # --- /doc:cloud_lakebase ---

    # --- doc:cloud_aws_rds ---
    # Direct Aurora writer/reader failover with RDS Global CA bundle
    pool = await pg.Pool.connect(
        "postgresql://app_iam@writer.rds.amazonaws.com,reader.rds.amazonaws.com/dorm"
        "?sslmode=verify-full&sslrootcert=/etc/ssl/rds-global-bundle.pem"
        "&target_session_attrs=read-write&connect_timeout=5",
        password=rds_iam_token,
        max_lifetime=600.0,  # rotate before 15-minute IAM token TTL
    )

    # Behind AWS RDS Proxy: avoid backend pinning by disabling named prepared statements
    proxy_pool = await pg.Pool.connect(
        "postgresql://app_iam@dorm-proxy.proxy-abc.eu-central-1.rds.amazonaws.com/dorm"
        "?sslmode=verify-full&sslrootcert=/etc/ssl/rds-global-bundle.pem",
        password=rds_iam_token,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
        max_lifetime=600.0,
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
        password=fetch_gcp_iam_token,
        max_lifetime=2700.0,
    )
    # --- /doc:cloud_gcp_mtls ---

    # --- doc:cloud_azure ---
    pool = await pg.Pool.connect(
        "postgresql://app_aad@dorm.postgres.database.azure.com:5432/dorm"
        "?sslmode=verify-full&sslrootcert=system",
        password=fetch_entra_id_token,
        pool_mode=pg.enums.PoolMode.TRANSACTION,  # when using built-in PgBouncer on port 6432
        max_lifetime=2700.0,
    )
    # --- /doc:cloud_azure ---

    # --- doc:cloud_snowflake ---
    pool = await pg.Pool.connect(
        "postgresql://app_user:secret@host.snowflake.postgres.example:5432/app"
        "?sslmode=verify-full&sslrootcert=system&connect_timeout=10",
        pool_mode=pg.enums.PoolMode.DIRECT,  # switch to "transaction" on pooled endpoints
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
    # --- doc:story03_panda_loop ---
    for guest in herd:
        await pool.execute(pg.insert(Guest).values(guest))
    # --- /doc:story03_panda_loop ---


async def _story_10_naive_tx(
    pool: pg.Pool,
    insert_booking: pg.Insert[Guest],
    insert_charge: pg.Insert[Guest],
) -> None:
    # --- doc:story10_panda_tx ---
    async with pool.transaction() as tx:  # RTT 1: BEGIN
        b = await tx.one(insert_booking)  # RTT 2: INSERT booking
        c = await tx.one(insert_charge)  # RTT 3: INSERT charge
        # RTT 4: COMMIT
    # --- /doc:story10_panda_tx ---
    _ = (b, c)


def test_story_10_prepare_snippet() -> None:
    # --- doc:story10_prepare ---
    FIND_GUEST_BY_EMAIL = pg.prepare(lambda email: pg.select(Guest).where(Guest.email == email))
    # --- /doc:story10_prepare ---
    bound = FIND_GUEST_BY_EMAIL.bind("jumbo@savanna.org")
    assert bound is not None


# ---------------------------------------------------------------------------
# docs/assimilation/frameworks/sqlalchemy.md
# ---------------------------------------------------------------------------


# --- doc:assimilate_sqlalchemy ---
async def assimilate_sqlalchemy(
    dsn: str,
    app: pgm.MigrationApp,
    adoption_map: pgm.AdoptionMap,
    schema: str = "public",
) -> None:
    async with await pg.Pool.connect(dsn, search_path=schema) as pool:
        ap = await pgm.plan_adoption(
            pool,
            app.tables,
            adoption=adoption_map,
            schema=schema,
            version="0001_assimilate",
            name="sqlalchemy_billing",
        )
        mig = pgm.Migration(
            version="0001_assimilate",
            name="sqlalchemy_billing",
            ops=ap.plan.ops,
        )
        await pgm.upgrade_schema(
            pool,
            (mig,),
            schema=schema,
            tables=app.tables,
            online=True,
            allow_breaking=True,
            allow_destructive=True,
            ignore_tables=app.ignore_tables,
        )
        drift = await pgm.check_drift(
            pool,
            schema=schema,
            tables=app.tables,
            ignore_tables=app.ignore_tables,
        )
        assert drift.in_sync


# --- /doc:assimilate_sqlalchemy ---


def test_assimilate_sqlalchemy_defined() -> None:
    assert callable(assimilate_sqlalchemy)


class _AsyncExtConn(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[object]: ...

    async def execute(self, sql: str) -> object: ...


# --- doc:assimilate_pure_sql_psycopg ---
async def assimilate_pure_sql(
    dsn: str,
    app: pgm.MigrationApp,
    adoption_map: pgm.AdoptionMap,
    connect_ext: Callable[[str], AbstractAsyncContextManager[_AsyncExtConn]],
    schema: str = "public",
) -> None:
    async with await pg.Pool.connect(dsn, search_path=schema) as pool:
        ap = await pgm.plan_adoption(
            pool,
            app.tables,
            adoption=adoption_map,
            schema=schema,
            version="0001_assimilate",
            name="pure_sql_billing",
        )

    # Phases 1-3: DROP VIEW + pgdorm transactional DDL + recreated VIEW in ONE atomic TX.
    async with connect_ext(dsn) as ext_conn, ext_conn.transaction():
        await ext_conn.execute(f'SET LOCAL search_path TO "{schema}", public')
        await ext_conn.execute("DROP VIEW v_open_orders")
        await pgm.execute_plan_tx(ap.plan, ext_conn.execute)
        await ext_conn.execute(
            """
            CREATE VIEW v_open_orders AS
            SELECT o.order_id, a.email, o.total_eur
            FROM "order" o
            JOIN account a USING (account_id)
            JOIN order_status_type s ON s.order_status_type_id = o.status_id
            WHERE s.code = 'pending'
            """
        )

    # Phase 4: run SyncTypeTable + CONCURRENTLY indexes + UNIQUE attach and record ledger.
    async with await pg.Pool.connect(dsn, search_path=schema) as pool:
        await pgm.finalize_external(
            pool, ap.plan, tables=app.tables, schema=schema, ignore_tables=app.ignore_tables
        )
        drift = await pgm.check_drift(
            pool, schema=schema, tables=app.tables, ignore_tables=app.ignore_tables
        )
        assert drift.in_sync


# --- /doc:assimilate_pure_sql_psycopg ---


# --- doc:assimilate_pure_sql_psql ---
async def assimilate_via_psql(
    dsn: str,
    app: pgm.MigrationApp,
    adoption_map: pgm.AdoptionMap,
    schema: str = "public",
) -> None:
    async with await pg.Pool.connect(dsn, search_path=schema) as pool:
        ap = await pgm.plan_adoption(
            pool,
            app.tables,
            adoption=adoption_map,
            schema=schema,
            version="0001_assimilate",
            name="pure_sql_billing",
        )

        tx_sql: list[str] = []

        async def _collect(stmt: str) -> None:
            tx_sql.append(stmt)

        await pgm.execute_plan_tx(ap.plan, _collect)
        script = (
            ";\n".join(
                [
                    f'SET search_path TO "{schema}", public',
                    "DROP VIEW v_open_orders",
                    *tx_sql,
                    """CREATE VIEW v_open_orders AS
                    SELECT o.order_id, a.email, o.total_eur
                    FROM "order" o
                    JOIN account a USING (account_id)
                    JOIN order_status_type s ON s.order_status_type_id = o.status_id
                    WHERE s.code = 'pending'""",
                ]
            )
            + ";\n"
        )

        subprocess.run(
            ["psql", dsn, "-v", "ON_ERROR_STOP=1", "--single-transaction"],
            input=script,
            text=True,
            check=True,
        )

        # Pass the SAME ap.plan into finalize_external() for Phase 4 online steps + ledger.
        await pgm.finalize_external(
            pool, ap.plan, tables=app.tables, schema=schema, ignore_tables=app.ignore_tables
        )


# --- /doc:assimilate_pure_sql_psql ---


def test_assimilate_pure_sql_defined() -> None:
    assert callable(assimilate_pure_sql)
    assert callable(assimilate_via_psql)


# ---------------------------------------------------------------------------
# Snippets for docs/guide/prepared-queries.md
# ---------------------------------------------------------------------------


# --- doc:prepared_panda_loop ---
async def panda_kiosk_tap(pool: pg.Pool, email: str) -> Guest:
    # Rebuilds the Python AST and compiles Rust SQL from scratch on every single tap!
    return await pool.one(pg.select(Guest).where(Guest.email == email))


# --- /doc:prepared_panda_loop ---


# --- doc:prepared_rocco_pooler ---
GUEST_BY_EMAIL = pg.prepare(pg.select(Guest).where(Guest.email == pg.param("email", str)))


async def kiosk_behind_rocco(dsn: str, email: str) -> Guest:
    # Rocco (PgBouncer / RDS Proxy / Supavisor) disables server-side Parse caching,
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


# --- /doc:prepared_rocco_pooler ---


# --- doc:prepared_decision_dynamic ---
def build_optional_guest_search(*, email: str | None = None, limit: int = 50) -> pg.Select[Guest]:
    # Optional filters change the SQL shape per request — keep dynamic queries ad-hoc.
    q = pg.select(Guest)
    if email is not None:
        q = q.where(Guest.email == email)
    return q.order_by(Guest.guest_id.asc()).limit(limit)


# --- /doc:prepared_decision_dynamic ---


def test_prepared_query_guide_snippets() -> None:
    assert callable(panda_kiosk_tap)
    assert callable(kiosk_behind_rocco)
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


class DirectoryEntry(pg.Table):
    directory_entry_id: pg.Col[int] = pg.pk(default=pg.identity())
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
from fastapi import Depends, FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402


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
    """Implements pg.TelemetryHook: emits one structured log record per wire Sync."""

    def on_flush(self, event: pg.WireFlushInfo) -> None:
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
) -> tuple[pg.Pool, pg.ReadPool]:
    writer = await pg.Pool.connect(writer_dsn)
    reader = await pg.ReadPool.connect(replica_dsn)
    return writer, reader


# --- /doc:prod_read_replica ---


def test_production_app_guide_snippets() -> None:
    app = create_app()
    assert app.title == "FastAPI"
    hook = StructuredLogHook()
    assert isinstance(hook, pg.TelemetryHook)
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
class GuestWithMessages:
    guest: Guest
    sent: list[GuestMessage]


async def load_guests_with_messages(pool: pg.Pool) -> list[GuestWithMessages]:
    # Replaces `guest.messages` lazy attributes: 2 RTTs total, zero N+1, zero __dict__.
    sent_rel = pg.SplitRelation(
        name="sent",
        child_table=GuestMessage,
        child_fk=GuestMessage.sender_guest_id,
        parent_key=Guest.guest_id,
        order_by=(GuestMessage.guest_message_id.asc(),),
    )
    bundle = await pool.split_load(
        pg.select(Guest).order_by(Guest.guest_id.asc()),
        relations=(sent_rel,),
    )
    return [
        GuestWithMessages(guest=g, sent=bundle.for_parent(sent_rel, g.guest_id))
        for g in bundle.parents
    ]


# --- /doc:port_slotted_models ---


# --- doc:port_apply_adoption ---
async def apply_adoption(
    dsn: str,
    app: pgm.MigrationApp,
    adoption: pgm.AdoptionMap,
    *,
    schema: str = "public",
    version: str = "0001_assimilate",
) -> None:
    """Copy-paste template for Assimilation Playbook Step 5 (zero view-rename impacts)."""
    async with await pg.Pool.connect(dsn, search_path=schema) as pool:
        ap = await pgm.plan_adoption(pool, app.tables, adoption=adoption, schema=schema)
        if ap.impact_warnings:
            raise RuntimeError(
                f"Found {len(ap.impact_warnings)} view/trigger impact(s); "
                "use the external-transaction bridge (execute_plan_tx + finalize_external)."
            )
        mig = pgm.Migration(version=version, name="assimilate_schema", ops=ap.plan.ops)
        await pgm.upgrade_schema(
            pool,
            (mig,),
            tables=app.tables,
            schema=schema,
            allow_breaking=True,
            ignore_tables=app.ignore_tables,
        )
        drift = await pgm.check_drift(
            pool, tables=app.tables, schema=schema, ignore_tables=app.ignore_tables
        )
        assert drift.in_sync, f"Residual drift after assimilation: {drift}"


# --- /doc:port_apply_adoption ---


def test_porting_guide_snippets() -> None:
    async def _one() -> int:
        return 1

    assert run_in_sync_job(_one()) == 1
    assert callable(load_guests_with_messages)
    assert callable(apply_adoption)

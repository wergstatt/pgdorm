"""Unit-tested Python recipes embedded in prepared-query, porting, migration, and story docs."""

import asyncio
import threading
from collections.abc import Coroutine
from concurrent.futures import CancelledError as FutureCancelledError
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from types import TracebackType
from typing import Self

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import typing as pgt
from tests.test_support.dorm import Booking, Guest, GuestReview, Region, SpeciesType

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# docs/story/03_bulk_insert_and_upsert.md & docs/story/10_pipelining_prepared_stream.md
# ---------------------------------------------------------------------------


async def _story_03_naive_loop(pool: pgd.Pool, herd: list[Guest]) -> None:
    # --- doc:story03_gerald_loop ---
    for guest in herd:
        await pool.execute(pgd.insert(Guest).values(guest))
    # --- /doc:story03_gerald_loop ---


async def _story_10_naive_tx(
    pool: pgd.Pool,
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
    FIND_GUEST_BY_EMAIL = pgd.prepare(lambda email: pgd.select(Guest).where(Guest.email == email))
    # --- /doc:story10_prepare ---
    bound = FIND_GUEST_BY_EMAIL.bind("jumbo@savanna.org")
    assert bound is not None


# ---------------------------------------------------------------------------
# Snippets for docs/guide/prepared-queries.md
# ---------------------------------------------------------------------------


# --- doc:prepared_adhoc_loop ---
async def adhoc_kiosk_tap(pool: pgd.Pool, email: str) -> Guest:
    # Rebuilds the Python AST and compiles SQL from scratch on every single tap!
    return await pool.one(pgd.select(Guest).where(Guest.email == email))


# --- /doc:prepared_adhoc_loop ---


# --- doc:prepared_transaction_pooler ---
GUEST_BY_EMAIL = pgd.prepare(pgd.select(Guest).where(Guest.email == pgd.param("email", str)))


async def kiosk_behind_pooler(dsn: str, email: str) -> Guest:
    # Transaction poolers (PgBouncer / RDS Proxy / Supavisor) disable server-side Parse caching,
    # yet pgd.prepare() STILL skips Python AST + SQL compilation on every request.
    pool = await pgd.Pool.connect(
        dsn,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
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
    q = pgd.select(Guest)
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
# Snippets for docs/guide/porting-existing-apps.md & docs/assimilation/index.md
# ---------------------------------------------------------------------------


# --- doc:port_sync_bridge ---
def run_in_sync_job[T](coro: Coroutine[object, object, T]) -> T:
    """Bridge one-off Celery tasks, management commands, or CLI scripts into async pgdorm."""
    return asyncio.run(coro)


# --- /doc:port_sync_bridge ---


# --- doc:port_async_pool_bridge ---
class AsyncPoolBridge:
    """Thread-safe daemon event-loop bridge hosting one pg.Pool for sync Flask/Django/WSGI apps."""

    __slots__ = ("_closed", "_lock", "_loop", "_pool", "_ready", "_stop", "_thread")

    def __init__(self, *, name: str = "pgdorm-loop") -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._pool: pgd.Pool | None = None
        self._closed = False
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, name=name, daemon=True)
        self._thread.start()
        self._ready.wait()

    def _run_loop(self) -> None:
        asyncio.run(self._serve())

    async def _serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self._ready.set()
        await self._stop.wait()

    def connect(
        self,
        dsn: str,
        *,
        max_size: int = 8,
        pool_mode: pgd.enums.PoolMode = pgd.enums.PoolMode.DIRECT,
    ) -> pgd.Pool:
        """Open the shared pg.Pool on the background loop (call once at WSGI worker startup)."""
        with self._lock:
            if self._closed:
                raise RuntimeError("AsyncPoolBridge is already closed")
            if self._pool is None:
                self._pool = self.run(pgd.Pool.connect(dsn, max_size=max_size, pool_mode=pool_mode))
            return self._pool

    @property
    def pool(self) -> pgd.Pool:
        if self._pool is None:
            raise RuntimeError("AsyncPoolBridge.connect(...) has not been called yet")
        return self._pool

    def run[T](self, coro: Coroutine[object, object, T], *, timeout: float | None = None) -> T:
        """Submit any async pgdorm coroutine from any sync worker thread and wait for its result."""
        with self._lock:
            if self._closed or self._loop is None:
                coro.close()
                raise RuntimeError("AsyncPoolBridge is closed")
            future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=timeout)
        except TimeoutError:
            future.cancel()
            raise

    def close(self) -> None:
        """Drain and close the pool, cancel remaining tasks, and join the thread (idempotent)."""
        with self._lock:
            if self._closed:
                return
            pool, self._pool = self._pool, None
            loop, stop = self._loop, self._stop
            self._closed = True
        if loop is not None:
            try:
                if pool is not None:
                    pool.drain()
                    asyncio.run_coroutine_threadsafe(pool.close(), loop).result(timeout=10.0)
            finally:
                if stop is not None:
                    loop.call_soon_threadsafe(stop.set)
        self._thread.join(timeout=5.0)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


# --- /doc:port_async_pool_bridge ---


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


async def load_guests_with_reviews(pool: pgd.Pool) -> list[GuestWithReviews]:
    # Replaces `guest.reviews` lazy attributes: 1 RTT total, zero N+1, zero __dict__.
    return await pool.all(
        pgd.select(Guest)
        .include(
            pgd.include(GuestReview, alias="reviews", order_by=(GuestReview.guest_review_id.asc(),))
        )
        .order_by(Guest.guest_id.asc())
        .into(GuestWithReviews)
    )


# --- /doc:port_slotted_models ---


# --- doc:adopt_existing_database ---
DESK_SCHEMA = pgd.Registry(Guest, GuestReview)


async def adopt_existing_database(dsn: str) -> None:
    """Baseline a dedicated pgdorm schema alongside untouched existing schemas."""
    async with await pgd.Pool.connect(dsn) as pool:
        await pgdm.baseline_schema(pool, DESK_SCHEMA, schema="desk", title="baseline_desk")
        drift = await pgdm.check_drift(pool, tables=DESK_SCHEMA, schema="desk")
        assert drift.in_sync


# --- /doc:adopt_existing_database ---


def test_porting_guide_snippets() -> None:
    async def _one() -> int:
        return 1

    assert run_in_sync_job(_one()) == 1
    assert callable(load_guests_with_reviews)
    assert callable(adopt_existing_database)

    async def _double(n: int) -> int:
        await asyncio.sleep(0)
        return n * 2

    async def _slow() -> None:
        await asyncio.sleep(5)

    with AsyncPoolBridge(name="pgdorm-test-bridge") as bridge:
        with pytest.raises(RuntimeError, match="not been called"):
            _ = bridge.pool
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(lambda n: bridge.run(_double(n)), range(8)))
        assert results == [n * 2 for n in range(8)]
        with pytest.raises(TimeoutError):
            bridge.run(_slow(), timeout=0.01)
    # Idempotent close and post-close guard.
    bridge.close()
    with pytest.raises(RuntimeError, match="closed"):
        bridge.run(_one())


def test_async_pool_bridge_close_unblocks_waiting_threads() -> None:
    """Closing the bridge cancels pending tasks so waiting sync threads never hang."""
    bridge = AsyncPoolBridge(name="pgdorm-close-unblock-test")
    started = threading.Barrier(21)
    outcomes: list[str] = []
    outcomes_lock = threading.Lock()

    async def _slow_work() -> str:
        await asyncio.sleep(5.0)
        return "done"

    def _worker() -> None:
        started.wait(timeout=3.0)
        try:
            res = bridge.run(_slow_work())
        except (FutureCancelledError, asyncio.CancelledError, RuntimeError) as exc:
            outcome = type(exc).__name__
        else:
            outcome = res
        with outcomes_lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=_worker, daemon=True) for _ in range(20)]
    for t in threads:
        t.start()
    started.wait(timeout=3.0)
    # Give worker threads a moment to submit their coroutines before closing.
    threading.Event().wait(0.05)
    bridge.close()

    for t in threads:
        t.join(timeout=3.0)
    assert [t.is_alive() for t in threads] == [False] * 20
    assert len(outcomes) == 20
    assert all(o in {"CancelledError", "RuntimeError"} for o in outcomes)

    async def _noop() -> int:
        return 1

    with pytest.raises(RuntimeError, match="closed"):
        bridge.run(_noop())


# ---------------------------------------------------------------------------
# Snippets for docs/guide/migrations-quickstart.md & docs/guide/prepared-queries.md
# ---------------------------------------------------------------------------


# --- doc:mig_app_programmatic ---
APP_SCHEMA = pgd.Registry(Region, Guest, GuestReview)
MIGRATION_APP = pgdm.MigrationApp(APP_SCHEMA)


async def sync_and_verify(pool: pgd.Pool) -> None:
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


async def query_ergonomics_examples(pool: pgd.Pool, guest_id: int) -> list[GuestSpeciesReviewsDto]:
    # 1. Single-column scalar list (`pool.scalars`, `tx.scalars`, `PipeHandle.scalars`)
    _emails: list[str] = await pool.scalars(
        pgd.select(Guest)
        .columns(Guest.email)
        .where(Guest.reinforced_floor & ~Guest.marketing_opt_in)
    )

    # 2. Positional pg.Range(lower, upper), scalar .contains(date), pg.lit(None), & currval in SET
    _stay_filter = Booking.stay.contains(date(2026, 7, 15))
    _stay_range = pgd.types.Range(date(2026, 7, 1), date(2026, 7, 31))
    _clear_phone = pgd.update(Guest).set(phone=pgd.lit(None)).where(Guest.guest_id == guest_id)
    _relink_booking = (
        pgd.update(Booking)
        .set(primary_guest_id=pgd.fn.currval(Guest.guest_id))
        .where(Booking.booking_id == 1)
    )

    # 3. Compose .columns(...) + .include(...) + .into(Dto) with IntEnum hydration
    q = (
        pgd.select(Guest)
        .columns(Guest.guest_id, Guest.species_type_id)
        .include(
            pgd.include(GuestReview, alias="reviews", order_by=(GuestReview.guest_review_id.asc(),))
        )
        .where(Guest.guest_id == guest_id)
        .into(GuestSpeciesReviewsDto)
    )
    _ = (_emails, _stay_filter, _stay_range, _clear_phone, _relink_booking)
    return await pool.all(q)


# --- /doc:query_ergonomics_showcase ---


def test_query_ergonomics_snippet() -> None:
    assert callable(query_ergonomics_examples)
    q = (
        pgd.select(Guest)
        .columns(Guest.guest_id, Guest.species_type_id)
        .include(
            pgd.include(GuestReview, alias="reviews", order_by=(GuestReview.guest_review_id.asc(),))
        )
        .into(GuestSpeciesReviewsDto)
    )
    compiled = pgd.compile(q)
    assert "species_type_id" in compiled.sql
    upd = pgd.compile(
        pgd.update(Booking)
        .set(primary_guest_id=pgd.fn.currval(Guest.guest_id))
        .where(Booking.booking_id == 1)
    )
    assert "currval" in upd.sql
    clr = pgd.compile(pgd.update(Guest).set(phone=pgd.lit(None)).where(Guest.guest_id == 1))
    assert "NULL" in clr.sql

"""Live PostgreSQL and PgBouncer integration tests for runtime safety guards and codecs."""

import asyncio
import copy
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import (
    TYPE_DORM_TABLES,
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Guest,
    KeycardIssue,
    LoyaltyTier,
    Region,
    Room,
    SecurityAlert,
)

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@dataclass(frozen=True, slots=True)
class _IntervalDto:
    iv: pg.Interval


@dataclass(frozen=True, slots=True)
class _TimedeltaDto:
    iv: timedelta


@dataclass(frozen=True, slots=True)
class _PlainDatetimeDto:
    ts: datetime


@dataclass(frozen=True, slots=True)
class _InfDatetimeDto:
    ts: datetime | pg.enums.PgInfinity


@dataclass(frozen=True, slots=True)
class _NonNullTextDto:
    label: str


async def test_multi_row_dml_rollback_atomicity_and_1rtt_pk_shortcuts(dorm_db: TestDB) -> None:
    await dorm_db.insert_many(
        [Region(code="AT-1", name="alpha"), Region(code="AT-2", name="alpha")]
    )

    upd = pg.update(Region).set(name="mutated").where(Region.name == "alpha").returning(Region)
    upd_scalar = (
        pg.update(Region).set(name="mutated").where(Region.name == "alpha").returning(Region.name)
    )
    dele = pg.delete(Region).where(Region.name == "alpha").returning(Region)

    for call in (
        lambda: dorm_db.one(upd),
        lambda: dorm_db.one_or_none(upd),
        lambda: dorm_db.scalar(upd_scalar),
        lambda: dorm_db.scalar_or_none(upd_scalar),
        lambda: dorm_db.json_one(upd),
        lambda: dorm_db.json_one_or_none(upd),
        lambda: dorm_db.one(dele),
    ):
        with pytest.raises(pg.MultipleResultsError):
            await call()
        rows = await dorm_db.all(pg.select(Region).where(Region.code.in_any(["AT-1", "AT-2"])))
        assert len(rows) == 2
        assert all(r.name == "alpha" for r in rows)

    # ScopedPool rolls back multi-row DML too.
    scoped = dorm_db.as_role(pg.Role("pgdorm_rls_user"))
    with pytest.raises(pg.MultipleResultsError):
        await scoped.one(upd)
    after_scoped = await dorm_db.all(pg.select(Region).where(Region.code.in_any(["AT-1", "AT-2"])))
    assert all(r.name == "alpha" for r in after_scoped)

    # Single-row Insert and PK update stay strictly 1 RTT.
    async with dorm_db.trace() as tr_ins:
        created = await dorm_db.insert(Region(code="AT-3", name="single"))
    assert tr_ins.rtts == 1

    async with dorm_db.trace() as tr_upd:
        updated = await dorm_db.update(created.region_id, pg.Patch(Region, name="updated"))
    assert tr_upd.rtts == 1
    assert updated.name == "updated"


async def test_on_commit_aggregates_all_failures_and_retry_never_replays_committed_tx(
    dorm_db: TestDB,
) -> None:
    events: list[str] = []

    async def _async_fail() -> None:
        events.append("async_fail")
        raise KeyError("hook_b")

    def _sync_fail() -> None:
        events.append("sync_fail")
        raise ValueError("hook_a")

    def _sync_ok() -> None:
        events.append("sync_ok")

    async def _commit_with_failing_hooks() -> None:
        async with dorm_db.transaction() as tx:
            tx.on_commit(_sync_fail)
            tx.on_commit(_sync_ok)
            tx.on_commit(_async_fail)
            await tx.execute(pg.insert(Region).values(Region(code="OC-1", name="committed")))

    with pytest.raises(pg.OnCommitError) as exc_info:
        await _commit_with_failing_hooks()

    assert events == ["sync_fail", "sync_ok", "async_fail"]
    assert len(exc_info.value.exceptions) == 2
    assert isinstance(exc_info.value.exceptions[0], ValueError)
    assert isinstance(exc_info.value.exceptions[1], KeyError)
    assert (await dorm_db.one(pg.select(Region).where(Region.code == "OC-1"))).name == "committed"

    # retry_transaction must NEVER replay after PostgreSQL commits even if a post-commit hook
    # raises RetryablePgError.
    attempts = 0

    async def _commit_then_fail_hook(tx: pg.Transaction) -> int:
        nonlocal attempts
        attempts += 1

        def _raise_retryable() -> None:
            raise pg.RetryablePgError("post-commit transient failure")

        tx.on_commit(_raise_retryable)
        row = await tx.one(
            pg.insert(Region).values(Region(code="OC-2", name="once")).returning(Region)
        )
        return row.region_id

    with pytest.raises(pg.OnCommitError):
        await dorm_db.retry_transaction(_commit_then_fail_hook)
    assert attempts == 1
    assert (await dorm_db.one(pg.select(Region).where(Region.code == "OC-2"))).name == "once"


async def test_role_required_settings_fail_closed_current_setting_and_repr_redaction(
    dorm_db: TestDB,
) -> None:
    tenant = pg.setting("app.tenant_id", int)
    role = pg.Role("pgdorm_rls_user").require_settings(tenant)

    with pytest.raises(ValueError, match="requires local_settings"):
        dorm_db.as_role(role)

    # Empty string and unset GUC both evaluate to SQL NULL under empty_as_null=True default.
    async with dorm_db.transaction() as tx:
        assert await tx.scalar(pg.select_expr(tenant.current())) is None
    async with dorm_db.transaction(pg.TxOptions(local_settings={"app.tenant_id": ""})) as tx:
        assert await tx.scalar(pg.select_expr(tenant.current())) is None

    scoped = dorm_db.as_role(role, local_settings={tenant: 77})
    async with dorm_db.trace() as tr:
        val = await scoped.scalar(pg.select_expr(tenant.current()))
    assert val == 77
    assert tr.rtts == 1

    # Pool/ReadPool/ScopedPool/DualPool repr never leaks passwords.
    for obj in (dorm_db, dorm_db.read_only(), scoped):
        r = repr(obj)
        assert "pgdorm_test_password" not in r
        assert "mode=" in r

    async with await pg.DualPool.connect(dorm_db.dsn, dorm_db.dsn) as dual:
        dr = repr(dual)
        assert "DualPool" in dr
        assert "pgdorm_test_password" not in dr


async def test_partition_idempotency_and_bounds_verification_live(pg_db: TestDB) -> None:
    await pg_db.create_all(
        *TYPE_DORM_TABLES, Region, Dormitory, Room, Guest, DoorEvent, SecurityAlert, KeycardIssue
    )

    bounds_utc = pg.PartitionBounds.range(
        datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
    )
    tz_plus2 = timezone(timedelta(hours=2))
    bounds_plus2 = pg.PartitionBounds.range(
        datetime(2026, 1, 1, 2, 0, tzinfo=tz_plus2),
        datetime(2026, 2, 1, 2, 0, tzinfo=tz_plus2),
    )
    bounds_diff = pg.PartitionBounds.range(
        datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
    )

    await pg_db.create_partition(DoorEvent, name="door_event_2026_01", bounds=bounds_utc)
    # Re-running with equivalent instant in a different TZ offset succeeds in 1 RTT.
    async with pg_db.trace() as tr:
        await pg_db.create_partition(DoorEvent, name="door_event_2026_01", bounds=bounds_plus2)
    assert tr.rtts == 1

    # Mismatched bounds raise SchemaLintError even with if_not_exists=True.
    with pytest.raises(pg.SchemaLintError, match="has bounds"):
        await pg_db.create_partition(DoorEvent, name="door_event_2026_01", bounds=bounds_diff)

    # LIST reordered + HASH + DEFAULT idempotency.
    await pg_db.create_partitions(
        SecurityAlert,
        [
            ("sec_alert_north", pg.PartitionBounds.list("NORTH", "WEST")),
            ("sec_alert_default", pg.PartitionBounds.default()),
        ],
    )
    await pg_db.create_partitions(
        SecurityAlert,
        [
            ("sec_alert_north", pg.PartitionBounds.list("WEST", "NORTH")),
            ("sec_alert_default", pg.PartitionBounds.default()),
        ],
    )
    await pg_db.create_partition(
        KeycardIssue, name="keycard_h0", bounds=pg.PartitionBounds.hash(modulus=2, remainder=0)
    )
    await pg_db.create_partition(
        KeycardIssue, name="keycard_h0", bounds=pg.PartitionBounds.hash(modulus=2, remainder=0)
    )
    # Non-idempotent (if_not_exists=False) single, batch, and transactional partition creation.
    await pg_db.create_partition(
        KeycardIssue,
        name="keycard_h1",
        bounds=pg.PartitionBounds.hash(modulus=2, remainder=1),
        if_not_exists=False,
    )
    await pg_db.create_partitions(
        DoorEvent,
        [
            (
                "door_event_2026_02",
                pg.PartitionBounds.range(
                    datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
                    datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
                ),
            )
        ],
        if_not_exists=False,
    )
    async with pg_db.transaction() as tx:
        await tx.create_partitions(
            DoorEvent,
            [
                (
                    "door_event_2026_03",
                    pg.PartitionBounds.range(
                        datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
                        datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
                    ),
                )
            ],
            if_not_exists=False,
        )


@pytest.mark.pool_mode("direct")
async def test_doctor_pooler_mode_direct_and_session_pool_mode(dorm_db: TestDB) -> None:
    report = await pg.doctor(dorm_db)
    pooler_chk = next(c for c in report.checks if c.name == "pooler_mode")
    assert pooler_chk.status is pg.enums.CheckStatus.PASS
    assert "direct PostgreSQL backend verified" in pooler_chk.detail

    session_pool = await pg.Pool.connect(
        dorm_db.dsn, max_size=1, pool_mode=pg.enums.PoolMode.SESSION
    )
    try:
        assert await session_pool.scalar(pg.select_expr(pg.lit(42))) == 42
        sess_report = await pg.doctor(session_pool)
        sess_chk = next(c for c in sess_report.checks if c.name == "pooler_mode")
        assert sess_chk.status is pg.enums.CheckStatus.PASS
        async with session_pool.listen("ch_session") as listener:
            assert listener is not None
    finally:
        await session_pool.close()


@pytest.mark.pool_mode("transaction")
async def test_doctor_warns_when_direct_pool_mode_targets_pgbouncer(
    pg_info: PgContainerInfo,
) -> None:
    direct_on_bouncer = await pg.Pool.connect(
        pg_info.dsn, max_size=1, pool_mode=pg.enums.PoolMode.DIRECT
    )
    try:
        report = await pg.doctor(direct_on_bouncer)
        pooler_chk = next(c for c in report.checks if c.name == "pooler_mode")
        assert pooler_chk.status is pg.enums.CheckStatus.WARN
    finally:
        await direct_on_bouncer.close()


async def test_interval_infinity_floored_mod_like_upsert_copy_replace_and_fork_guard(
    dorm_db: TestDB,
) -> None:
    # 1. Lossless Interval round-trip and month-bearing timedelta rejection.
    iv = pg.Interval(months=1, days=2, microseconds=500)
    iv_row = await dorm_db.one(pg.select_expr(pg.lit(iv).alias("iv")).into(_IntervalDto))
    assert iv_row.iv == iv

    with pytest.raises(ValueError, match="month"):
        await dorm_db.one(pg.select_expr(pg.lit(iv).alias("iv")).into(_TimedeltaDto))

    td_row = await dorm_db.one(
        pg.select_expr(pg.lit(pg.Interval(days=2, microseconds=500)).alias("iv")).into(
            _TimedeltaDto
        )
    )
    assert td_row.iv == timedelta(days=2, microseconds=500)

    # 2. PostgreSQL 'infinity' rejected on plain datetime, accepted on datetime | PgInfinity.
    inf_expr = pg.lit("infinity").cast("timestamptz").alias("ts")
    with pytest.raises(ValueError, match="infinity"):
        await dorm_db.one(pg.select_expr(inf_expr).into(_PlainDatetimeDto))
    inf_row = await dorm_db.one(pg.select_expr(inf_expr).into(_InfDatetimeDto))
    assert inf_row.ts is pg.enums.PgInfinity.POSITIVE

    # 3. NULL rejected on non-optional DTO field.
    with pytest.raises((TypeError, ValueError), match="NULL"):
        await dorm_db.one(
            pg.select_expr(pg.lit(None, pg_type="text").alias("label")).into(_NonNullTextDto)
        )

    # 4. Python-floored modulo on negative integers.
    neg_mod = await dorm_db.one(
        pg.select_expr(pg.lit(-7, pg_type=pg.Int4) % 3, pg.lit(7, pg_type=pg.Int4) % -3)
    )
    assert neg_mod == (2, -2)

    # 5. LIKE wildcard escaping (.startswith / .endswith / .contains) & supplied-set upsert.
    await dorm_db.insert_many(
        [
            Guest(
                email="wild@savanna.org",
                first_name="100%_Alpha",
                last_name=r"Tail\End",
                loyalty_tier_type_id=LoyaltyTier.GOLD,
                peanut_points=900,
            ),
            Guest(
                email="plain@savanna.org",
                first_name="1000XAlpha",
                last_name="TailXEnd",
                peanut_points=10,
            ),
        ]
    )
    sw = await dorm_db.all(pg.select(Guest).where(Guest.first_name.startswith("100%_")))
    assert [g.email for g in sw] == ["wild@savanna.org"]
    ew = await dorm_db.all(pg.select(Guest).where(Guest.last_name.endswith(r"\End")))
    assert [g.email for g in ew] == ["wild@savanna.org"]
    ct = await dorm_db.all(
        pg.select(Guest).where(Guest.first_name.contains("%_alpha", case_sensitive=False))
    )
    assert [g.email for g in ct] == ["wild@savanna.org"]

    # Upsert with by_name=True preserves omitted defaults (loyalty_tier_type_id, peanut_points).
    refresh = Guest(email="wild@savanna.org", first_name="Updated", last_name="StillWild")
    upserted = await dorm_db.one(
        pg.insert(Guest)
        .values(refresh)
        .on_conflict_do_update(Guest.email, by_name=True)
        .returning(Guest)
    )
    assert upserted.first_name == "Updated"
    assert upserted.loyalty_tier_type_id is LoyaltyTier.GOLD
    assert upserted.peanut_points == 900

    # 6. copy.replace preserves hydrated xmin for update_versioned.
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="CP1",
                name="Copy Dorm",
                city="Lisbon",
                country="PT",
                timezone="UTC",
                opened_on=datetime(2025, 1, 1, tzinfo=UTC).date(),
            )
        )
        .returning(Dormitory)
    )
    note = await dorm_db.one(
        pg.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm.dormitory_id, message="v1"))
        .returning(FrontDeskNote)
    )
    cloned = copy.replace(note, message="local draft")
    saved = await dorm_db.update_versioned(cloned, pg.Patch(FrontDeskNote, message="v2"))
    assert saved.message == "v2"
    assert isinstance(UUID(str(upserted.public_id)), UUID)

    # 7. Post-fork runtime guard in a POSIX child process fails fast instead of deadlocking.
    fork_script = (
        "import asyncio, os, pgdorm as pg\n"
        f"pool = asyncio.run(pg.Pool.connect({dorm_db.dsn!r}, max_size=1))\n"
        "assert asyncio.run(pool.scalar(pg.select_expr(pg.lit(1)))) == 1\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    try:\n"
        "        asyncio.run(pool.scalar(pg.select_expr(pg.lit(2))))\n"
        "        os._exit(2)\n"
        "    except pg.PgdormError as exc:\n"
        "        os._exit(0 if 'fork' in str(exc).lower() else 3)\n"
        "_, status = os.waitpid(pid, 0)\n"
        "assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, status\n"
        "asyncio.run(pool.close())\n"
    )
    proc = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", fork_script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr

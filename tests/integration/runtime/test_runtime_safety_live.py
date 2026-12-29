"""Live PostgreSQL and PgBouncer integration tests for runtime safety guards and codecs."""

import asyncio
import copy
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

import pgdorm as pgd
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
    assert_matches,
    contains,
    create,
    each,
    has_length,
    instance_of,
    is_,
)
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
    iv: pgd.types.Interval


@dataclass(frozen=True, slots=True)
class _TimedeltaDto:
    iv: timedelta


@dataclass(frozen=True, slots=True)
class _PlainDatetimeDto:
    ts: datetime


@dataclass(frozen=True, slots=True)
class _InfDatetimeDto:
    ts: datetime | pgd.enums.PgInfinity


@dataclass(frozen=True, slots=True)
class _NonNullTextDto:
    label: str


async def test_multi_row_dml_rollback_atomicity_and_1rtt_pk_shortcuts(dorm_db: TestDB) -> None:
    await dorm_db.insert_many(
        [Region(code="AT-1", name="alpha"), Region(code="AT-2", name="alpha")]
    )

    upd = pgd.update(Region).set(name="mutated").where(Region.name == "alpha").returning(Region)
    upd_scalar = (
        pgd.update(Region).set(name="mutated").where(Region.name == "alpha").returning(Region.name)
    )
    dele = pgd.delete(Region).where(Region.name == "alpha").returning(Region)

    for call in (
        lambda: dorm_db.one(upd),
        lambda: dorm_db.one_or_none(upd),
        lambda: dorm_db.scalar(upd_scalar),
        lambda: dorm_db.scalar_or_none(upd_scalar),
        lambda: dorm_db.json_one(upd),
        lambda: dorm_db.json_one_or_none(upd),
        lambda: dorm_db.one(dele),
    ):
        with pytest.raises(pgd.errors.MultipleResultsError):
            await call()
        rows = await dorm_db.all(pgd.select(Region).where(Region.code.in_any(["AT-1", "AT-2"])))
        assert_matches(rows, has_length(2) & each(name="alpha"))

    # ScopedPool rolls back multi-row DML too.
    scoped = dorm_db.as_role(pgd.Role("pgdorm_rls_user"))
    with pytest.raises(pgd.errors.MultipleResultsError):
        await scoped.one(upd)
    after_scoped = await dorm_db.all(pgd.select(Region).where(Region.code.in_any(["AT-1", "AT-2"])))
    assert_matches(after_scoped, has_length(2) & each(name="alpha"))

    # Single-row Insert and PK update stay strictly 1 RTT.
    async with dorm_db.trace() as tr_ins:
        created = await dorm_db.insert(Region(code="AT-3", name="single"))
    assert tr_ins.rtts == 1

    async with dorm_db.trace() as tr_upd:
        updated = await dorm_db.update(created.region_id, pgd.Patch(Region, name="updated"))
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
            await tx.execute(pgd.insert(Region).values(Region(code="OC-1", name="committed")))

    with pytest.raises(pgd.errors.OnCommitError) as exc_info:
        await _commit_with_failing_hooks()

    assert events == ["sync_fail", "sync_ok", "async_fail"]
    assert_matches(exc_info.value.exceptions, [instance_of(ValueError), instance_of(KeyError)])
    assert (await dorm_db.one(pgd.select(Region).where(Region.code == "OC-1"))).name == "committed"

    # retry_transaction must NEVER replay after PostgreSQL commits even if a post-commit hook
    # raises RetryablePgError.
    attempts = 0

    async def _commit_then_fail_hook(tx: pgd.Transaction) -> int:
        nonlocal attempts
        attempts += 1

        def _raise_retryable() -> None:
            raise pgd.errors.RetryablePgError("post-commit transient failure")

        tx.on_commit(_raise_retryable)
        row = await tx.one(
            pgd.insert(Region).values(Region(code="OC-2", name="once")).returning(Region)
        )
        return row.region_id

    with pytest.raises(pgd.errors.OnCommitError):
        await dorm_db.retry_transaction(_commit_then_fail_hook)
    assert attempts == 1
    assert (await dorm_db.one(pgd.select(Region).where(Region.code == "OC-2"))).name == "once"


async def test_role_required_settings_fail_closed_current_setting_and_repr_redaction(
    dorm_db: TestDB,
) -> None:
    tenant = pgd.setting("app.tenant_id", int)
    role = pgd.Role("pgdorm_rls_user", required_settings=(tenant,))

    with pytest.raises(ValueError, match="requires local_settings"):
        dorm_db.as_role(role)

    # Empty string and unset GUC both evaluate to SQL NULL under empty_as_null=True default.
    async with dorm_db.transaction() as tx:
        assert await tx.scalar(pgd.select_expr(tenant.current())) is None
    async with dorm_db.transaction(pgd.TxOptions(local_settings={"app.tenant_id": ""})) as tx:
        assert await tx.scalar(pgd.select_expr(tenant.current())) is None

    scoped = dorm_db.as_role(role, local_settings={tenant: 77})
    async with dorm_db.trace() as tr:
        val = await scoped.scalar(pgd.select_expr(tenant.current()))
    assert val == 77
    assert tr.rtts == 1

    # Pool/ReadPool/ScopedPool/DualPool repr never leaks passwords.
    for obj in (dorm_db, dorm_db.read_only(), scoped):
        assert_matches(repr(obj), ~contains("pgdorm_test_password") & contains("mode="))

    async with await pgd.DualPool.connect(dorm_db.dsn, dorm_db.dsn) as dual:
        assert_matches(repr(dual), contains("DualPool") & ~contains("pgdorm_test_password"))


async def test_partition_idempotency_and_bounds_verification_live(pg_db: TestDB) -> None:
    await pg_db.create_all(
        *TYPE_DORM_TABLES, Region, Dormitory, Room, Guest, DoorEvent, SecurityAlert, KeycardIssue
    )

    bounds_utc = pgd.PartitionBounds.range(
        datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
    )
    tz_plus2 = timezone(timedelta(hours=2))
    bounds_plus2 = pgd.PartitionBounds.range(
        datetime(2026, 1, 1, 2, 0, tzinfo=tz_plus2),
        datetime(2026, 2, 1, 2, 0, tzinfo=tz_plus2),
    )
    bounds_diff = pgd.PartitionBounds.range(
        datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
    )

    await pg_db.create_partition(DoorEvent, name="door_event_2026_01", bounds=bounds_utc)
    # Re-running with equivalent instant in a different TZ offset succeeds in 1 RTT.
    async with pg_db.trace() as tr:
        await pg_db.create_partition(DoorEvent, name="door_event_2026_01", bounds=bounds_plus2)
    assert tr.rtts == 1

    # Mismatched bounds raise SchemaLintError even with if_not_exists=True.
    with pytest.raises(pgd.errors.SchemaLintError, match="has bounds"):
        await pg_db.create_partition(DoorEvent, name="door_event_2026_01", bounds=bounds_diff)

    # LIST reordered + HASH + DEFAULT idempotency.
    await pg_db.create_partitions(
        SecurityAlert,
        [
            ("sec_alert_north", pgd.PartitionBounds.list("NORTH", "WEST")),
            ("sec_alert_default", pgd.PartitionBounds.default()),
        ],
    )
    await pg_db.create_partitions(
        SecurityAlert,
        [
            ("sec_alert_north", pgd.PartitionBounds.list("WEST", "NORTH")),
            ("sec_alert_default", pgd.PartitionBounds.default()),
        ],
    )
    await pg_db.create_partition(
        KeycardIssue, name="keycard_h0", bounds=pgd.PartitionBounds.hash(modulus=2, remainder=0)
    )
    await pg_db.create_partition(
        KeycardIssue, name="keycard_h0", bounds=pgd.PartitionBounds.hash(modulus=2, remainder=0)
    )
    # Test all partition bound types (int, Decimal, datetime, Timestamp, date, str, UUID, bool),
    # slight-diff rejection, rollback on failed verification, and cross-session TZ behavior.
    from datetime import date
    from decimal import Decimal
    from uuid import UUID

    from tests.test_support.model_fixtures import (
        InlineRangePartLog,
        PartBoolListTable,
        PartDateRangeTable,
        PartDecimalRangeTable,
        PartIntListTable,
        PartIntRangeTable,
        PartTimestampRangeTable,
        PartUuidListTable,
    )

    part_tables = (
        PartIntRangeTable,
        PartIntListTable,
        PartDecimalRangeTable,
        InlineRangePartLog,
        PartTimestampRangeTable,
        PartDateRangeTable,
        PartUuidListTable,
        PartBoolListTable,
    )
    await pg_db.create_all(*part_tables)
    u1 = UUID("01900000-0000-7000-8000-000000000011")
    u2 = UUID("01900000-0000-7000-8000-000000000022")
    cases: list[tuple[type[pgd.Table], str, pgd.PartitionBounds]] = [
        (PartIntRangeTable, "p_int_rng", pgd.PartitionBounds.range(0, 1000)),
        (PartIntListTable, "p_int_lst", pgd.PartitionBounds.list(1, 2)),
        (PartDecimalRangeTable, "p_dec_int", pgd.PartitionBounds.range(0, 1000)),
        (
            PartDecimalRangeTable,
            "p_dec_dec",
            pgd.PartitionBounds.range(Decimal("1000.0"), Decimal("2000.5")),
        ),
        (
            InlineRangePartLog,
            "p_tstz_dt",
            pgd.PartitionBounds.range(
                datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
                datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
            ),
        ),
        (
            InlineRangePartLog,
            "p_tstz_date",
            pgd.PartitionBounds.range(date(2026, 2, 1), date(2026, 3, 1)),
        ),
        (
            InlineRangePartLog,
            "p_tstz_str",
            pgd.PartitionBounds.range("2026-03-01", "2026-04-01"),
        ),
        (
            PartTimestampRangeTable,
            "p_ts_date",
            pgd.PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1)),
        ),
        (
            PartTimestampRangeTable,
            "p_ts_naive",
            pgd.PartitionBounds.range(
                datetime(2026, 2, 1, 0, 0),
                datetime(2026, 3, 1, 0, 0),
                allow_naive=True,
            ),
        ),
        (
            PartDateRangeTable,
            "p_date_date",
            pgd.PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1)),
        ),
        (
            PartDateRangeTable,
            "p_date_dt",
            pgd.PartitionBounds.range(
                datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
                datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
            ),
        ),
        (PartUuidListTable, "p_uuid_lst", pgd.PartitionBounds.list(u1, u2)),
        (PartBoolListTable, "p_bool_lst", pgd.PartitionBounds.list(True)),
    ]
    for tbl, pname, bnds in cases:
        await pg_db.create_partition(tbl, name=pname, bounds=bnds)
        await pg_db.create_partition(tbl, name=pname, bounds=bnds)

    # Slight differences (1000 vs 1001, 1 second) are rejected.
    with pytest.raises(pgd.errors.SchemaLintError, match="has bounds"):
        await pg_db.create_partition(
            PartIntRangeTable, name="p_int_rng", bounds=pgd.PartitionBounds.range(0, 1001)
        )
    with pytest.raises(pgd.errors.SchemaLintError, match="has bounds"):
        await pg_db.create_partition(
            InlineRangePartLog,
            name="p_tstz_dt",
            bounds=pgd.PartitionBounds.range(
                datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
                datetime(2026, 2, 1, 0, 0, 1, tzinfo=UTC),
            ),
        )

    # If verification fails after creating a new partition in a batch, the new partition is dropped
    # while any pre-existing partition stays intact.
    with pytest.raises(pgd.errors.SchemaLintError, match="has bounds"):
        await pg_db.create_partitions(
            PartIntRangeTable,
            [
                ("p_int_rolled_back", pgd.PartitionBounds.range(2000, 3000)),
                ("p_int_rng", pgd.PartitionBounds.range(0, 1001)),
            ],
        )
    # Creating `p_int_rolled_back` with different bounds now succeeds (nothing left behind).
    await pg_db.create_partition(
        PartIntRangeTable,
        name="p_int_rolled_back",
        bounds=pgd.PartitionBounds.range(5000, 6000),
    )

    # Cross-session timezone semantics:
    # - timestamptz with tz-aware datetime matches across UTC & America/New_York
    # - timestamptz with naive date matches in the same non-UTC TZ (Europe/Berlin),
    #   and rejects when re-called in a different TZ (America/New_York) because the instant differs
    # - timestamp without tz & date match across UTC & America/New_York
    async with pg_db.transaction(
        pgd.TxOptions(local_settings={"TimeZone": "America/New_York"})
    ) as tx_ny:
        await tx_ny.create_partitions(
            InlineRangePartLog,
            [
                (
                    "p_tstz_dt",
                    pgd.PartitionBounds.range(
                        datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
                        datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
                    ),
                )
            ],
        )
        await tx_ny.create_partitions(
            PartTimestampRangeTable,
            [("p_ts_date", pgd.PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1)))],
        )
        await tx_ny.create_partitions(
            PartDateRangeTable,
            [("p_date_date", pgd.PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1)))],
        )

    async with pg_db.transaction(
        pgd.TxOptions(local_settings={"TimeZone": "Europe/Berlin"})
    ) as tx_ber1:
        await tx_ber1.create_partitions(
            InlineRangePartLog,
            [("p_tstz_berlin", pgd.PartitionBounds.range(date(2026, 6, 1), date(2026, 7, 1)))],
        )
    async with pg_db.transaction(
        pgd.TxOptions(local_settings={"TimeZone": "Europe/Berlin"})
    ) as tx_ber2:
        await tx_ber2.create_partitions(
            InlineRangePartLog,
            [("p_tstz_berlin", pgd.PartitionBounds.range(date(2026, 6, 1), date(2026, 7, 1)))],
        )
    with pytest.raises(pgd.errors.SchemaLintError, match="has bounds"):
        async with pg_db.transaction(
            pgd.TxOptions(local_settings={"TimeZone": "America/New_York"})
        ) as tx_ny2:
            await tx_ny2.create_partitions(
                InlineRangePartLog,
                [
                    (
                        "p_tstz_berlin",
                        pgd.PartitionBounds.range(date(2026, 6, 1), date(2026, 7, 1)),
                    )
                ],
            )

    # Non-idempotent (if_not_exists=False) single, batch, and transactional partition creation.
    await pg_db.create_partition(
        KeycardIssue,
        name="keycard_h1",
        bounds=pgd.PartitionBounds.hash(modulus=2, remainder=1),
        if_not_exists=False,
    )
    await pg_db.create_partitions(
        DoorEvent,
        [
            (
                "door_event_2026_02",
                pgd.PartitionBounds.range(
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
                    pgd.PartitionBounds.range(
                        datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
                        datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
                    ),
                )
            ],
            if_not_exists=False,
        )


@pytest.mark.pool_mode("direct")
async def test_doctor_pooler_mode_direct_and_session_pool_mode(dorm_db: TestDB) -> None:
    report = await pgd.doctor(dorm_db)
    pooler_chk = next(c for c in report.checks if c.name == "pooler_mode")
    assert_matches(
        pooler_chk,
        status=is_(pgd.enums.CheckStatus.PASS),
        detail=contains("direct PostgreSQL backend verified"),
    )

    session_pool = await pgd.Pool.connect(
        dorm_db.dsn, max_size=1, pool_mode=pgd.enums.PoolMode.SESSION
    )
    try:
        assert await session_pool.scalar(pgd.select_expr(pgd.lit(42))) == 42
        sess_report = await pgd.doctor(session_pool)
        sess_chk = next(c for c in sess_report.checks if c.name == "pooler_mode")
        assert sess_chk.status is pgd.enums.CheckStatus.PASS
        async with session_pool.listen(pgd.Channel("ch_session")) as listener:
            assert listener is not None
    finally:
        await session_pool.close()


@pytest.mark.pool_mode("transaction")
async def test_doctor_warns_when_direct_pool_mode_targets_pgbouncer(
    pg_info: PgContainerInfo,
) -> None:
    direct_on_bouncer = await pgd.Pool.connect(
        pg_info.dsn, max_size=1, pool_mode=pgd.enums.PoolMode.DIRECT
    )
    try:
        report = await pgd.doctor(direct_on_bouncer)
        pooler_chk = next(c for c in report.checks if c.name == "pooler_mode")
        assert pooler_chk.status is pgd.enums.CheckStatus.WARN
    finally:
        await direct_on_bouncer.close()


async def test_interval_infinity_floored_mod_like_upsert_copy_replace_and_fork_guard(
    dorm_db: TestDB,
) -> None:
    # 1. Lossless Interval round-trip and month-bearing timedelta rejection.
    iv = pgd.types.Interval(months=1, days=2, microseconds=500)
    iv_row = await dorm_db.one(pgd.select_expr(pgd.lit(iv).alias("iv")).into(_IntervalDto))
    assert iv_row.iv == iv

    with pytest.raises(ValueError, match="month"):
        await dorm_db.one(pgd.select_expr(pgd.lit(iv).alias("iv")).into(_TimedeltaDto))

    td_row = await dorm_db.one(
        pgd.select_expr(pgd.lit(pgd.types.Interval(days=2, microseconds=500)).alias("iv")).into(
            _TimedeltaDto
        )
    )
    assert td_row.iv == timedelta(days=2, microseconds=500)

    # 2. PostgreSQL 'infinity' rejected on plain datetime, accepted on datetime | PgInfinity.
    inf_expr = pgd.lit("infinity").cast(datetime).alias("ts")
    with pytest.raises(ValueError, match="infinity"):
        await dorm_db.one(pgd.select_expr(inf_expr).into(_PlainDatetimeDto))
    inf_row = await dorm_db.one(pgd.select_expr(inf_expr).into(_InfDatetimeDto))
    assert inf_row.ts is pgd.enums.PgInfinity.POSITIVE

    # 3. NULL rejected on non-optional DTO field.
    with pytest.raises((TypeError, ValueError), match="NULL"):
        await dorm_db.one(
            pgd.select_expr(pgd.lit(None, pg_type="text").alias("label")).into(_NonNullTextDto)
        )

    # 4. Python-floored modulo on negative integers.
    neg_mod = await dorm_db.one(
        pgd.select_expr(
            pgd.lit(-7, pg_type=pgd.types.Int4) % 3, pgd.lit(7, pg_type=pgd.types.Int4) % -3
        )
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
    sw = await dorm_db.all(pgd.select(Guest).where(Guest.first_name.startswith("100%_")))
    assert [g.email for g in sw] == ["wild@savanna.org"]
    ew = await dorm_db.all(pgd.select(Guest).where(Guest.last_name.endswith(r"\End")))
    assert [g.email for g in ew] == ["wild@savanna.org"]
    ct = await dorm_db.all(
        pgd.select(Guest).where(Guest.first_name.contains("%_alpha", case_sensitive=False))
    )
    assert [g.email for g in ct] == ["wild@savanna.org"]

    # Upsert with by_name=True preserves omitted defaults (loyalty_tier_type_id, peanut_points).
    refresh = Guest(email="wild@savanna.org", first_name="Updated", last_name="StillWild")
    upserted = await dorm_db.one(
        pgd.insert(Guest)
        .values(refresh)
        .on_conflict_do_update(Guest.email, by_name=True)
        .returning(Guest)
    )
    assert_matches(
        upserted,
        first_name="Updated",
        loyalty_tier_type_id=is_(LoyaltyTier.GOLD),
        peanut_points=900,
        public_id=instance_of(UUID),
    )

    # 6. copy.replace preserves hydrated xmin for optimistic-locked update().
    note = await create(dorm_db, FrontDeskNote, message="v1")
    cloned = copy.replace(note, message="local draft")
    saved = await dorm_db.update(cloned, pgd.Patch(FrontDeskNote, message="v2"))
    assert saved.message == "v2"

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
        "    except pg.errors.PgdormError as exc:\n"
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

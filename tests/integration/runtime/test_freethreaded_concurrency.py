import asyncio
import concurrent.futures
import os
import sys
import threading
import uuid

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Guest, Species
from tests.test_support.model_fixtures import (
    AuditTag,
    ClickPayload,
    MemberProfile,
    ProfilePrefs,
    ViewPayload,
)

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]

_THREAD_COUNT = 8
_ROUNDS_PER_THREAD = 6
_MODEL_ITERS_PER_THREAD = 80


class _SharedTelemetryHook:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.flush_count = 0
        self.op_tags: list[str] = []
        self.error_sqlstates: list[str] = []

    def on_flush(self, event: pgt.WireFlushInfo) -> None:
        with self._lock:
            self.flush_count += 1
            if event.error_sqlstate is not None:
                self.error_sqlstates.append(event.error_sqlstate)
            for stmt in event.statements:
                if stmt.op_tag is not None:
                    self.op_tags.append(stmt.op_tag)


def test_freethreaded_runtime_gil_contract() -> None:
    gil_enabled = sys._is_gil_enabled()
    assert isinstance(gil_enabled, bool)
    if os.environ.get("PGDORM_REQUIRE_FREETHREADED") == "1":
        assert gil_enabled is False, (
            "PGDORM_REQUIRE_FREETHREADED=1 requires GIL-disabled CPython 3.15t, "
            "but sys._is_gil_enabled() returned True"
        )


def test_multithreaded_model_create_and_patch_construction() -> None:
    barrier = threading.Barrier(_THREAD_COUNT)

    def _worker(tid: int) -> int:
        barrier.wait(timeout=30.0)
        built = 0
        for idx in range(_MODEL_ITERS_PER_THREAD):
            email = f"mt-model-{tid}-{idx}@dorm.test"
            create_dto: pgd.Create[Guest] = pgd.Create(
                Guest,
                email=email,
                first_name=f"Ada{tid}",
                last_name=f"Tusk{idx}",
                species_type_id=Species.SAVANNA if idx % 2 == 0 else Species.FOREST,
                peanut_points=tid * 100 + idx,
                marketing_opt_in=(idx % 2 == 0),
            )
            model = create_dto.to_model()
            assert model.email == email
            assert model.peanut_points == tid * 100 + idx

            patch: pgd.Patch[Guest] = (
                pgd.Patch(Guest)
                .set(Guest.peanut_points, model.peanut_points + 1)
                .set(Guest.pillow, f"moss-{tid}")
                .set(Guest.phone, None)
            )
            assert patch.get(Guest.peanut_points) == model.peanut_points + 1
            assert patch.get(Guest.pillow) == f"moss-{tid}"

            profile = MemberProfile(
                prefs=ProfilePrefs(theme=f"theme-{tid}", alerts=True, tags=[f"t{tid}", f"r{idx}"]),
                audit=AuditTag(source=f"worker-{tid}", score=idx),
                payload=(
                    ClickPayload(target=f"btn-{idx}")
                    if idx % 2 == 0
                    else ViewPayload(seconds=idx + 1)
                ),
            )
            assert profile.prefs.theme == f"theme-{tid}"
            assert profile.audit.source == f"worker-{tid}"
            built += 1
        return built

    with concurrent.futures.ThreadPoolExecutor(max_workers=_THREAD_COUNT) as executor:
        futures = [executor.submit(_worker, tid) for tid in range(_THREAD_COUNT)]
        counts = [fut.result() for fut in futures]

    assert counts == [_MODEL_ITERS_PER_THREAD] * _THREAD_COUNT


async def _run_thread_db_workload(
    *,
    tid: int,
    run_id: str,
    dsn: str,
    pool_mode: pgd.enums.PoolMode,
    shared_hook: _SharedTelemetryHook,
    barrier: threading.Barrier,
) -> tuple[int, list[int]]:
    pool = await pgd.Pool.connect(
        dsn,
        max_size=2,
        pool_mode=pool_mode,
    )
    pool.set_telemetry(shared_hook)
    guest_ids: list[int] = []
    profile_ids: list[int] = []
    try:
        barrier.wait(timeout=30.0)
        for round_idx in range(_ROUNDS_PER_THREAD):
            email = f"ft-{run_id}-t{tid}-r{round_idx}@dorm.test"
            create_dto = pgd.Create(
                Guest,
                email=email,
                first_name=f"Ele{tid}",
                last_name=f"Round{round_idx}",
                species_type_id=Species.SAVANNA if round_idx % 2 == 0 else Species.FOREST,
                peanut_points=tid * 10 + round_idx,
                marketing_opt_in=(round_idx % 2 == 0),
            )
            patch = (
                pgd.Patch(Guest)
                .set(Guest.peanut_points, tid * 10 + round_idx + 5)
                .set(Guest.pillow, f"feather-{tid}-{round_idx}")
            )

            async with pool.transaction() as tx:
                inserted = await tx.one(
                    pgd.insert(Guest)
                    .values(create_dto)
                    .returning(Guest)
                    .tag(f"ft.guest_insert.{tid}")
                )
                assert inserted.email == email
                assert inserted.full_name == f"Ele{tid} Round{round_idx}"
                assert isinstance(inserted.public_id, uuid.UUID)

                updated = await tx.one(
                    pgd.update(Guest)
                    .patch(patch)
                    .where(Guest.guest_id == inserted.guest_id)
                    .returning(Guest)
                    .tag(f"ft.guest_patch.{tid}")
                )
                assert updated.peanut_points == tid * 10 + round_idx + 5
                assert updated.pillow == f"feather-{tid}-{round_idx}"
                guest_ids.append(updated.guest_id)

            expected_prefs = ProfilePrefs(
                theme=f"ft-{run_id}-t{tid}-r{round_idx}",
                alerts=(round_idx % 2 == 0),
                tags=[f"t{tid}", f"r{round_idx}"],
            )
            expected_audit = AuditTag(source=f"thread-{tid}", score=round_idx + 1)
            expected_payload: ClickPayload | ViewPayload = (
                ClickPayload(target=f"action-{tid}-{round_idx}")
                if round_idx % 2 == 0
                else ViewPayload(seconds=tid * 10 + round_idx)
            )
            expected_plain: ClickPayload | ViewPayload = (
                ViewPayload(seconds=round_idx + 1)
                if round_idx % 2 == 0
                else ClickPayload(target=f"plain-{tid}")
            )

            prof = await pool.one(
                pgd.insert(MemberProfile)
                .values(
                    MemberProfile(
                        prefs=expected_prefs,
                        opt_prefs=expected_prefs if round_idx % 2 == 0 else None,
                        audit=expected_audit,
                        opt_audit=expected_audit if round_idx % 2 == 1 else None,
                        payload=expected_payload,
                        plain_union=expected_plain,
                    )
                )
                .returning(MemberProfile)
                .tag(f"ft.jsonb_insert.{tid}")
            )
            assert prof.prefs == expected_prefs
            assert prof.audit == expected_audit
            assert prof.payload == expected_payload
            assert prof.plain_union == expected_plain
            profile_ids.append(prof.member_profile_id)

            async with pool.pipeline() as pipe:
                h_guests = pipe.add(
                    pgd.select(Guest)
                    .where(Guest.guest_id.in_any(guest_ids))
                    .order_by(Guest.guest_id.asc())
                    .tag(f"ft.guest_hydrate.{tid}")
                )
                h_prof = pipe.add(
                    pgd.select(MemberProfile)
                    .where(MemberProfile.member_profile_id == prof.member_profile_id)
                    .tag(f"ft.jsonb_hydrate.{tid}")
                )
                h_eq = pipe.add(
                    pgd.select(MemberProfile)
                    .columns(MemberProfile.member_profile_id)
                    .where(
                        (MemberProfile.member_profile_id == prof.member_profile_id)
                        & (MemberProfile.prefs == expected_prefs)
                    )
                    .tag(f"ft.jsonb_op.{tid}")
                )

            hydrated_guests = h_guests.all()
            assert len(hydrated_guests) == len(guest_ids)
            assert all(g.first_name == f"Ele{tid}" for g in hydrated_guests)

            hydrated_prof = h_prof.one()
            assert hydrated_prof.prefs == expected_prefs
            assert hydrated_prof.audit == expected_audit
            assert hydrated_prof.payload == expected_payload
            assert h_eq.one() == (prof.member_profile_id,)

        # Exercise dynamic telemetry swap and detach concurrently across threads.
        local_hook = _SharedTelemetryHook()
        pool.set_telemetry(local_hook)
        local_count = await pool.scalar(
            pgd.select(Guest)
            .columns(pgd.fn.count())
            .where(Guest.guest_id.in_any(guest_ids))
            .tag(f"ft.local_hook.{tid}")
        )
        assert local_count == _ROUNDS_PER_THREAD
        assert f"ft.local_hook.{tid}" in local_hook.op_tags

        pool.set_telemetry(None)
        detached_count = await pool.scalar(
            pgd.select(MemberProfile)
            .columns(pgd.fn.count())
            .where(MemberProfile.member_profile_id.in_any(profile_ids))
        )
        assert detached_count == _ROUNDS_PER_THREAD
    finally:
        await pool.close()

    return len(guest_ids), profile_ids


async def test_multithreaded_live_pg_hydration_jsonb_and_telemetry(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await dorm_db.create_all(MemberProfile)
    run_id = uuid.uuid4().hex[:8]
    shared_hook = _SharedTelemetryHook()
    assert isinstance(shared_hook, pgt.TelemetryHook)
    barrier = threading.Barrier(_THREAD_COUNT)

    def _thread_entry(tid: int) -> tuple[int, list[int]]:
        return asyncio.run(
            _run_thread_db_workload(
                tid=tid,
                run_id=run_id,
                dsn=dorm_db.dsn,
                pool_mode=pg_info.pool_mode,
                shared_hook=shared_hook,
                barrier=barrier,
            )
        )

    all_profile_ids: list[int] = []
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=_THREAD_COUNT) as executor:
            futures = [executor.submit(_thread_entry, tid) for tid in range(_THREAD_COUNT)]
            results = [fut.result() for fut in futures]

        assert [(g_cnt, len(p_ids)) for g_cnt, p_ids in results] == [
            (_ROUNDS_PER_THREAD, _ROUNDS_PER_THREAD)
        ] * _THREAD_COUNT
        all_profile_ids = [pid for _, p_ids in results for pid in p_ids]

        expected_rows = _THREAD_COUNT * _ROUNDS_PER_THREAD
        total_guests = await dorm_db.scalar(
            pgd.select(Guest).columns(pgd.fn.count()).where(Guest.email.like(f"ft-{run_id}-%"))
        )
        assert total_guests == expected_rows

        total_profiles = await dorm_db.scalar(
            pgd.select(MemberProfile)
            .columns(pgd.fn.count())
            .where(MemberProfile.member_profile_id.in_any(all_profile_ids))
        )
        assert total_profiles == expected_rows

        assert shared_hook.error_sqlstates == []
        assert shared_hook.flush_count >= expected_rows * 3
        for tid in range(_THREAD_COUNT):
            assert shared_hook.op_tags.count(f"ft.guest_insert.{tid}") == _ROUNDS_PER_THREAD
            assert shared_hook.op_tags.count(f"ft.guest_patch.{tid}") == _ROUNDS_PER_THREAD
            assert shared_hook.op_tags.count(f"ft.jsonb_insert.{tid}") == _ROUNDS_PER_THREAD
            assert shared_hook.op_tags.count(f"ft.guest_hydrate.{tid}") == _ROUNDS_PER_THREAD
            assert shared_hook.op_tags.count(f"ft.jsonb_hydrate.{tid}") == _ROUNDS_PER_THREAD
            assert shared_hook.op_tags.count(f"ft.jsonb_op.{tid}") == _ROUNDS_PER_THREAD
    finally:
        if all_profile_ids:
            await dorm_db.execute(
                pgd.delete(MemberProfile).where(
                    MemberProfile.member_profile_id.in_any(all_profile_ids)
                )
            )


async def test_shared_pool_across_multiple_threads_and_event_loops(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    shared_pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pg_info.pool_mode,
    )
    thread_count = 4
    barrier = threading.Barrier(thread_count)

    async def _worker_async(tid: int) -> int:
        barrier.wait(timeout=30.0)
        total = 0
        for idx in range(5):
            val = await shared_pool.scalar(pgd.select_expr(pgd.lit(tid * 10 + idx)))
            assert val == tid * 10 + idx
            st = shared_pool.stats()
            assert st.connections_opened >= 1
            if idx == 2:
                shared_pool.drain()
            total += 1
        return total

    def _thread_entry(tid: int) -> int:
        return asyncio.run(_worker_async(tid))

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=thread_count) as executor:
            futures = [executor.submit(_thread_entry, tid) for tid in range(thread_count)]
            assert [f.result() for f in futures] == [5] * thread_count
    finally:
        await shared_pool.close()
    final_stats = shared_pool.stats()
    assert final_stats.connections_open == 0
    assert final_stats.connections_closed == final_stats.connections_opened

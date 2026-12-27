"""Live PG tests for `NativePgCluster`, session `admin_pool` reuse, `reset`, and `rollback`."""

import asyncio
import contextlib
import importlib
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import (
    NativePgCluster,
    PgContainerInfo,
    RollbackTestDB,
    find_native_pg_binaries,
    make_db_fixtures,
)
from tests.test_support.dorm import Region
from tests.test_support.fixtures import direct_db_dsn

pytestmark = pytest.mark.integration


def _fixture_fn(fixture: Any) -> Any:
    return fixture._fixture_function


def _make_fake_req(*, cli_dsn: str | None = None, keep: bool = False, failed: bool = False) -> Any:
    def _getoption(_self: object, name: str) -> object:
        if name == "--pgdorm-dsn":
            return cli_dsn
        if name == "--pgdorm-keep-db-on-failure":
            return keep
        return False

    return type(
        "_Req",
        (),
        {
            "config": type(
                "_Cfg",
                (),
                {"getoption": _getoption, "workerinput": {"workerid": "master"}},
            )(),
            "node": type("_Node", (), {"_pgdorm_test_failed": failed})(),
        },
    )()


async def test_native_pg_cluster_fast_cached_boot_and_clean_teardown() -> None:
    bins = find_native_pg_binaries(19)
    assert bins is not None, "Expected native PostgreSQL 19 binaries on this host"

    # Ensure template cache is warm, then measure cached clone + boot time
    with NativePgCluster(major=19, binaries=bins) as warm:
        assert warm.port != 5432

    t0 = time.perf_counter()
    cluster = NativePgCluster(major=19, binaries=bins).start()
    boot_ms = (time.perf_counter() - t0) * 1000.0
    work_dir = cluster._work_dir
    try:
        assert cluster.port != 5432
        assert work_dir is not None
        assert work_dir.is_dir()
        assert boot_ms < 250.0, f"NativePgCluster cached boot took {boot_ms:.1f}ms"
        async with await pgd.Pool.connect(cluster.dsn, max_size=2) as pool:
            assert pool.server_version_num // 10_000 == 19
            assert await pool.one(pgd.select_expr(pgd.lit(42))) == (42,)
    finally:
        cluster.stop()
    assert not work_dir.exists()


async def test_make_db_fixtures_reuses_session_admin_pool(
    pg_info: PgContainerInfo,
) -> None:
    direct_dsn = direct_db_dsn(pg_info)
    fixtures = make_db_fixtures(pgd.Registry(Region), dsn=direct_dsn, isolation="template")
    pg_tpl_fn = _fixture_fn(fixtures["pg_template"])
    db_fn = _fixture_fn(fixtures["db"])

    def _enter() -> tuple[Iterator[Any], Any]:
        gen: Iterator[Any] = pg_tpl_fn(direct_dsn)
        return gen, next(gen)

    def _exit(gen: Iterator[Any]) -> None:
        with contextlib.suppress(StopIteration):
            next(gen)

    tpl_gen, spec = await asyncio.to_thread(_enter)
    try:
        assert spec.admin_holder is not None
        # Two consecutive per-test clones reuse the exact same session admin_pool
        agen1 = db_fn(spec, _make_fake_req())
        db1 = await agen1.__anext__()
        admin_after_1 = spec.admin_holder._pool
        assert admin_after_1 is not None
        await db1.insert(Region(code="EU", name="Europe"))
        with contextlib.suppress(StopAsyncIteration):
            await agen1.__anext__()

        agen2 = db_fn(spec, _make_fake_req())
        db2 = await agen2.__anext__()
        assert spec.admin_holder._pool is admin_after_1
        assert await db2.all(pgd.select(Region)) == []
        with contextlib.suppress(StopAsyncIteration):
            await agen2.__anext__()
        await spec.admin_holder.close_if_same_loop()
    finally:
        await asyncio.to_thread(_exit, tpl_gen)


async def test_make_db_fixtures_reset_and_rollback_isolation_live(
    pg_info: PgContainerInfo,
    tmp_path: Path,
) -> None:
    _ = tmp_path
    direct_dsn = direct_db_dsn(pg_info)

    # 1. isolation="reset": clears tables in 1 RTT after each test
    reset_fixtures = make_db_fixtures((Region,), dsn=direct_dsn, isolation="reset")
    tpl_fn = _fixture_fn(reset_fixtures["pg_template"])
    db_fn = _fixture_fn(reset_fixtures["db"])

    def _enter_tpl(fn: Any) -> tuple[Iterator[Any], Any]:
        gen: Iterator[Any] = fn(direct_dsn)
        return gen, next(gen)

    def _exit_tpl(gen: Iterator[Any]) -> None:
        with contextlib.suppress(StopIteration):
            next(gen)

    reset_gen, reset_spec = await asyncio.to_thread(_enter_tpl, tpl_fn)
    try:
        agen1 = db_fn(reset_spec, _make_fake_req())
        db1 = await agen1.__anext__()
        await db1.insert(Region(code="NA", name="North America"))
        assert len(await db1.all(pgd.select(Region))) == 1
        with contextlib.suppress(StopAsyncIteration):
            await agen1.__anext__()

        agen2 = db_fn(reset_spec, _make_fake_req())
        db2 = await agen2.__anext__()
        assert await db2.all(pgd.select(Region)) == []
        with contextlib.suppress(StopAsyncIteration):
            await agen2.__anext__()
    finally:
        await asyncio.to_thread(_exit_tpl, reset_gen)

    # 2. isolation="rollback": rolls back writes, supports savepoints, guards CONCURRENTLY/LISTEN
    rb_fixtures = make_db_fixtures((Region,), dsn=direct_dsn, isolation="rollback")
    rb_tpl_fn = _fixture_fn(rb_fixtures["pg_template"])
    rb_db_fn = _fixture_fn(rb_fixtures["db"])

    rb_gen, rb_spec = await asyncio.to_thread(_enter_tpl, rb_tpl_fn)
    try:
        agen_rb1 = rb_db_fn(rb_spec, _make_fake_req())
        rb1 = await agen_rb1.__anext__()
        try:
            assert isinstance(rb1, RollbackTestDB)
            created = await rb1.insert(Region(code="SA", name="South America"))
            assert (await rb1.get(Region, created.region_id)) is not None
            assert await rb1.exists(Region, created.region_id) is True

            # Nested transaction uses savepoint: inner rollback preserves outer row, commit keeps it
            async with rb1.transaction() as inner_ok:
                await inner_ok.insert(Region(code="OC", name="Oceania"))
            assert len(await rb1.all(pgd.select(Region))) == 2

            async def _abort_inner() -> None:
                async with rb1.transaction() as inner_bad:
                    await inner_bad.insert(Region(code="AN", name="Antarctica"))
                    raise ValueError("abort-sp")

            with pytest.raises(ValueError, match="abort-sp"):
                await _abort_inner()
            assert len(await rb1.all(pgd.select(Region))) == 2

            # Fail-fast guards for CONCURRENTLY and LISTEN/NOTIFY
            with pytest.raises(RuntimeError, match="LISTEN/NOTIFY"):
                await rb1.notify("events", "ping")
            with pytest.raises(RuntimeError, match="LISTEN/NOTIFY"):
                rb1.listen("events")
            with pytest.raises(RuntimeError, match="LISTEN/NOTIFY"):
                await rb1.all(pgd.select_expr(pgd.func("pg_notify", "events", "ping")))
            with pytest.raises(RuntimeError, match="CONCURRENTLY"):
                await pgdm.apply_ddl(
                    rb1,
                    pgdm.CreateIndex(
                        table="region",
                        index=pgdm.IndexSnapshot(name="ix_region_name_conc", columns=("name",)),
                    ),
                    schema="core",
                    online=True,
                )
        finally:
            with contextlib.suppress(StopAsyncIteration):
                await agen_rb1.__anext__()

        # Second rollback test sees 0 persisted rows from rb1!
        agen_rb2 = rb_db_fn(rb_spec, _make_fake_req())
        rb2 = await agen_rb2.__anext__()
        assert await rb2.all(pgd.select(Region)) == []
        with contextlib.suppress(StopAsyncIteration):
            await agen_rb2.__anext__()
    finally:
        await asyncio.to_thread(_exit_tpl, rb_gen)

    # Confirm testing module stays lazy even after live usage
    _ = importlib.import_module("pgdorm.testing")

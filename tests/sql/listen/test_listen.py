from pathlib import Path

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.sql.listen.schema import EventLog


async def test_listen_notify_transactional_delivery_and_pgbouncer_guard(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(EventLog)
    channel = f"orders_{pg_db.schema}"

    # Under PgBouncer transaction pooling, LISTEN must fail loudly!
    if pg_info.pgbouncer:
        with pytest.raises(RuntimeError, match="pool_mode='direct'"):
            async with pg_db.listen(channel):
                pass
        return

    async with pg_db.listen(channel) as listener:
        # 1. Direct notify arrives immediately with exact channel + payload + sender pid
        await pg_db.notify(channel, "order:42")
        note = await listener.recv(timeout=2.0)
        assert note is not None
        assert note.channel == channel
        assert note.payload == "order:42"
        assert note.pid > 0

        # 2. Transactional NOTIFY is only delivered on COMMIT (never on ROLLBACK!)
        with pytest.raises(RuntimeError, match="abort-notify"):
            async with pg_db.transaction() as tx:
                await tx.notify(channel, "rolled-back")
                raise RuntimeError("abort-notify")

        assert await listener.recv(timeout=0.1) is None

        async with pg_db.transaction() as tx:
            await tx.execute(
                pg.insert(EventLog).values(EventLog(channel=channel, payload="committed:99"))
            )
            await tx.notify(channel, "committed:99")

        committed = await listener.recv(timeout=2.0)
        assert committed is not None
        assert committed.payload == "committed:99"

        await listener.unlisten(channel)
        await pg_db.notify(channel, "after-unlisten")
        assert await listener.recv(timeout=0.1) is None

    if pg_info.major_version == 18:
        q = pg.select(EventLog).order_by(EventLog.event_log_id.asc()).tag("sql.list_event_logs")
        plan = await pg_db.explain(q, disable_seqscan=True)
        readme_md, schema_svg = render_scenario_readme(
            title="Asynchronous PostgreSQL `LISTEN` / `NOTIFY`",
            overview=(
                "Dedicated PG v3 async `Listener` (`async with pool.listen(...)`) with bounded "
                "`recv(timeout=...)`, transactional `tx.notify(...)` ACID delivery (only emitted "
                "on `COMMIT`, never on `ROLLBACK`), and loud failure under "
                "`pool_mode='transaction'`."
            ),
            tables=[EventLog],
            records=[
                SpecRecord(
                    test_name="list_event_logs",
                    sql=plan.sql,
                    rtts=1,
                    plan_summary=plan.summary(),
                )
            ],
            test_file="test_listen.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


async def test_listen_async_iterator_and_dynamic_channel_subscribe(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    if pg_info.pgbouncer:
        return

    with pytest.raises(ValueError, match="at least one channel"):
        async with pg_db.listen():
            pass

    ch1 = f"stream_a_{pg_db.schema}"
    ch2 = f"stream_b_{pg_db.schema}"
    async with pg_db.listen(ch1) as listener:
        await listener.listen(ch2)
        await pg_db.notify(ch1, "msg-a")
        await pg_db.notify(ch2, "msg-b")

        received: list[tuple[str, str]] = []
        async for note in listener:
            received.append((note.channel, note.payload))
            if len(received) == 2:
                break
        assert received == [(ch1, "msg-a"), (ch2, "msg-b")]

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.runtime.listen.schema import EventLog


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
        async def _abort_notify() -> None:
            async with pg_db.transaction() as tx:
                await tx.notify(channel, "rolled-back")
                raise RuntimeError("abort-notify")

        with pytest.raises(RuntimeError, match="abort-notify"):
            await _abort_notify()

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


async def test_listen_async_iterator_and_dynamic_channel_subscribe(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    if pg_info.pgbouncer:
        return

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

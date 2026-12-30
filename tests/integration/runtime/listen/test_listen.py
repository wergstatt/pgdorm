import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

import pytest
from pydantic import BaseModel, Field

import pgdorm as pgd
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.test_support.dorm import Region


@dataclass(frozen=True, kw_only=True, slots=True)
class _OrderEventDc:
    event_id: UUID
    order_code: str
    total: Decimal
    created_at: datetime


class _OrderEventModel(BaseModel):
    event_id: UUID
    order_code: str
    total: Decimal


class _GuestCreated(BaseModel):
    kind: Literal["created"] = "created"
    guest_id: int
    name: str


class _GuestDeleted(BaseModel):
    kind: Literal["deleted"] = "deleted"
    guest_id: int


type _GuestUnionEvent = Annotated[_GuestCreated | _GuestDeleted, Field(discriminator="kind")]


async def test_listen_notify_transactional_delivery_and_pgbouncer_guard(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    channel = pgd.Channel(f"orders_{dorm_db.schema}")

    # Under PgBouncer transaction pooling, LISTEN must fail loudly!
    if pg_info.pgbouncer:
        with pytest.raises(RuntimeError, match="pool_mode='direct'"):
            async with dorm_db.listen(channel):
                pass
        return

    async with dorm_db.listen(channel) as listener:
        # 1. Direct notify arrives immediately with exact channel + payload + sender pid
        await dorm_db.notify(channel, "order:42")
        note = await listener.recv(timeout=2.0)
        assert isinstance(note, pgd.runtime.Notification)
        assert note.channel == channel.name
        assert note.payload == "order:42"
        assert note.pid > 0

        # 2. Transactional NOTIFY is only delivered on COMMIT (never on ROLLBACK!)
        async def _abort_notify() -> None:
            async with dorm_db.transaction() as tx:
                await tx.notify(channel, "rolled-back")
                raise RuntimeError("abort-notify")

        with pytest.raises(RuntimeError, match="abort-notify"):
            await _abort_notify()

        assert await listener.recv(timeout=0.1) is None

        async with dorm_db.transaction() as tx:
            await tx.execute(pgd.insert(Region).values(Region(code="LST1", name="committed:99")))
            await tx.notify(channel, "committed:99")

        committed = await listener.recv(timeout=2.0)
        assert isinstance(committed, pgd.runtime.Notification)
        assert committed.payload == "committed:99"

        await listener.unlisten(channel)
        await dorm_db.notify(channel, "after-unlisten")
        assert await listener.recv(timeout=0.1) is None


async def test_listen_async_iterator_and_dynamic_channel_subscribe(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    if pg_info.pgbouncer:
        return

    ch1 = pgd.Channel(f"stream_a_{pg_db.schema}")
    ch2 = pgd.Channel(f"stream_b_{pg_db.schema}")
    async with pg_db.listen(ch1) as listener:
        await listener.listen(ch2)
        await pg_db.notify(ch1, "msg-a")
        await pg_db.notify(ch2, "msg-b")

        received: list[tuple[str, str]] = []
        async for note in listener:
            assert isinstance(note, pgd.runtime.Notification)
            received.append((note.channel, note.payload))
            if len(received) == 2:
                break
        assert received == [(ch1.name, "msg-a"), (ch2.name, "msg-b")]

        await listener.unlisten_all()
        await pg_db.notify(ch1, "ignored-a")
        await pg_db.notify(ch2, "ignored-b")
        assert await listener.recv(timeout=0.1) is None


async def test_listen_typed_payloads_shutdown_and_auto_reconnect(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    if pg_info.pgbouncer:
        return

    # 1. Multi-channel typed Dataclass and Pydantic LISTEN/NOTIFY round-trips on one listener
    dc_ch = pgd.Channel(f"typed_dc_{pg_db.schema}", _OrderEventDc)
    pyd_ch = pgd.Channel(f"typed_pyd_{pg_db.schema}", _OrderEventModel)
    uid = pgd.new_uuidv7()
    dc_payload = _OrderEventDc(
        event_id=uid,
        order_code="ORD-101",
        total=Decimal("99.50"),
        created_at=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )
    pyd_payload = _OrderEventModel(event_id=uid, order_code="ORD-202", total=Decimal("15.25"))

    async with pg_db.listen(dc_ch, pyd_ch) as multi_listener:
        async with pg_db.transaction() as tx:
            await tx.notify(dc_ch, dc_payload)
            await tx.notify(pyd_ch, pyd_payload)

        got_dc = await multi_listener.recv(timeout=2.0)
        assert isinstance(got_dc, pgd.runtime.Notification)
        assert got_dc.channel == dc_ch.name
        assert got_dc.payload == dc_payload
        assert got_dc.reconnected is False

        got_pyd = await multi_listener.recv(timeout=2.0)
        assert isinstance(got_pyd, pgd.runtime.Notification)
        assert got_pyd.channel == pyd_ch.name
        assert got_pyd.payload == pyd_payload
        assert got_pyd.reconnected is False

    # 1b. Typed pg.Channel[T] with discriminated union payload round-trip
    union_ch = pgd.Channel[_GuestUnionEvent](f"union_{pg_db.schema}", _GuestUnionEvent)
    ev_created = _GuestCreated(guest_id=10, name="Bram")
    ev_deleted = _GuestDeleted(guest_id=11)
    async with pg_db.listen(union_ch) as union_listener:
        async with pg_db.transaction() as tx:
            await tx.notify(union_ch, ev_created)
            await tx.notify(union_ch, ev_deleted)
        n1 = await union_listener.recv(timeout=2.0)
        n2 = await union_listener.recv(timeout=2.0)
        assert isinstance(n1, pgd.runtime.Notification)
        assert isinstance(n2, pgd.runtime.Notification)
        assert n1.payload == ev_created
        assert n2.payload == ev_deleted

    # 2. pool.close() wakes an actively awaiting async-for listener cleanly
    close_pool = await pgd.Pool.connect(pg_db.dsn, max_size=2, pool_mode=pgd.enums.PoolMode.DIRECT)
    woke_cleanly = False
    async with close_pool.listen(pgd.Channel(f"close_ch_{pg_db.schema}")) as listener:

        async def _consume() -> list[str]:
            return [
                note.payload
                async for note in listener
                if isinstance(note, pgd.runtime.Notification)
            ]

        consumer = asyncio.create_task(_consume())
        await asyncio.sleep(0.05)
        await close_pool.close()
        received = await asyncio.wait_for(consumer, timeout=3.0)
        assert received == []
        woke_cleanly = True
    assert woke_cleanly

    # 3. auto_reconnect=True recovers after TCP drop against live PostgreSQL and flags reconnected
    reconn_ch = pgd.Channel(f"reconn_{pg_db.schema}")
    active_writers: list[asyncio.StreamWriter] = []
    relay_connected = asyncio.Event()

    async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while chunk := await reader.read(65536):
                writer.write(chunk)
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    async def _relay(c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter) -> None:
        u_reader, u_writer = await asyncio.open_connection(pg_info.host, pg_info.port)
        active_writers.extend((c_writer, u_writer))
        relay_connected.set()
        await asyncio.gather(_pipe(c_reader, u_writer), _pipe(u_reader, c_writer))

    from urllib.parse import urlsplit, urlunsplit

    proxy = await asyncio.start_server(_relay, "127.0.0.1", 0)
    proxy_port = proxy.sockets[0].getsockname()[1]
    parts = urlsplit(pg_db.dsn)
    proxy_dsn = urlunsplit(
        (
            parts.scheme,
            f"{pg_info.user}:{pg_info.password}@127.0.0.1:{proxy_port}",
            parts.path,
            parts.query,
            parts.fragment,
        )
    )
    try:
        async with (
            await pgd.Pool.connect(
                proxy_dsn, max_size=2, pool_mode=pgd.enums.PoolMode.DIRECT
            ) as rpool,
            rpool.listen(reconn_ch, auto_reconnect=True) as listener,
        ):
            await pg_db.notify(reconn_ch, "before-drop")
            first = await listener.recv(timeout=2.0)
            assert isinstance(first, pgd.runtime.Notification)
            assert first.payload == "before-drop"
            assert first.reconnected is False

            # Sever active relay sockets while recv() is waiting
            recv_task = asyncio.create_task(listener.recv(timeout=8.0))
            await asyncio.sleep(0.05)
            relay_connected.clear()
            for w in active_writers:
                w.close()
            active_writers.clear()

            # Wait for the listener's new TCP session, then notify until LISTEN re-subscribes
            await asyncio.wait_for(relay_connected.wait(), timeout=5.0)
            gap = await recv_task
            assert isinstance(gap, pgd.ListenGap)
            recv_task = asyncio.create_task(listener.recv(timeout=8.0))
            while not recv_task.done():
                await pg_db.notify(reconn_ch, "after-reconnect")
                await asyncio.sleep(0.05)
            second = await recv_task
            assert isinstance(second, pgd.runtime.Notification)
            assert second.payload == "after-reconnect"
            assert second.reconnected is True

            # Drain any duplicate post-reconnect notify before asserting steady-state delivery
            while (extra := await listener.recv(timeout=0.05)) is not None:
                assert isinstance(extra, pgd.runtime.Notification)
                assert extra.payload == "after-reconnect"

            await pg_db.notify(reconn_ch, "steady")
            third = await listener.recv(timeout=2.0)
            assert isinstance(third, pgd.runtime.Notification)
            assert third.payload == "steady"
            assert third.reconnected is False
    finally:
        proxy.close()
        await proxy.wait_closed()


async def test_listen_dynamic_subscribe_across_drop_and_reconnect(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    if pg_info.pgbouncer:
        return

    from urllib.parse import urlsplit, urlunsplit

    ch_a = pgd.Channel(f"reconn_dyn_a_{pg_db.schema}")
    ch_b = pgd.Channel(f"reconn_dyn_b_{pg_db.schema}")
    active_writers: list[asyncio.StreamWriter] = []
    relay_connected = asyncio.Event()

    async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while chunk := await reader.read(65536):
                writer.write(chunk)
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    async def _relay(c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter) -> None:
        u_reader, u_writer = await asyncio.open_connection(pg_info.host, pg_info.port)
        active_writers.extend((c_writer, u_writer))
        relay_connected.set()
        await asyncio.gather(_pipe(c_reader, u_writer), _pipe(u_reader, c_writer))

    proxy = await asyncio.start_server(_relay, "127.0.0.1", 0)
    proxy_port = proxy.sockets[0].getsockname()[1]
    parts = urlsplit(pg_db.dsn)
    proxy_dsn = urlunsplit(
        (
            parts.scheme,
            f"{pg_info.user}:{pg_info.password}@127.0.0.1:{proxy_port}",
            parts.path,
            parts.query,
            parts.fragment,
        )
    )
    try:
        async with (
            await pgd.Pool.connect(
                proxy_dsn, max_size=2, pool_mode=pgd.enums.PoolMode.DIRECT
            ) as rpool,
            rpool.listen(ch_a, auto_reconnect=True) as listener,
        ):
            await pg_db.notify(ch_a, "1")
            first = await listener.recv(timeout=2.0)
            assert isinstance(first, pgd.runtime.Notification)
            assert (first.channel, first.payload) == (ch_a.name, "1")

            # Drop the listener connection before dynamically subscribing to ch_b.
            relay_connected.clear()
            for w in active_writers:
                w.close()
            active_writers.clear()
            await asyncio.sleep(0.05)

            with pytest.raises(pgd.errors.PgdormError):
                await listener.listen(ch_b)

            # Receiving triggers reconnect, yields ListenGap, and re-subscribes both ch_a and ch_b.
            recv_task = asyncio.create_task(listener.recv(timeout=8.0))
            await asyncio.wait_for(relay_connected.wait(), timeout=5.0)
            gap2 = await recv_task
            assert isinstance(gap2, pgd.ListenGap)
            recv_task = asyncio.create_task(listener.recv(timeout=8.0))
            while not recv_task.done():
                await pg_db.notify(ch_b, "2")
                await asyncio.sleep(0.05)
            second = await recv_task
            assert isinstance(second, pgd.runtime.Notification)
            assert (second.channel, second.payload) == (ch_b.name, "2")
            assert second.reconnected is True

            while (extra := await listener.recv(timeout=0.05)) is not None:
                assert isinstance(extra, pgd.runtime.Notification)
                assert (extra.channel, extra.payload) == (ch_b.name, "2")

            await pg_db.notify(ch_a, "3")
            third = await listener.recv(timeout=2.0)
            assert isinstance(third, pgd.runtime.Notification)
            assert (third.channel, third.payload) == (ch_a.name, "3")
    finally:
        proxy.close()
        await proxy.wait_closed()

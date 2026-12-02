"""Drop-in Python `eventsourcing` `ApplicationRecorder` on assimilated `pgdorm` tables."""

import asyncio
from collections.abc import Coroutine, Sequence
from typing import Any
from uuid import UUID

from eventsourcing.persistence import (
    ApplicationRecorder,
    IntegrityError,
    Notification,
    StoredEvent,
    Subscription,
)

import pgdorm as pg


class StoredEventRow(pg.Table):
    """Assimilated `stored_events` table with `BIGINT GENERATED ALWAYS AS IDENTITY` PK."""

    stored_event_row_id: pg.Col[int] = pg.pk(default=pg.identity())
    originator_id: pg.Col[UUID]
    originator_version: pg.Col[int]
    topic: pg.Col[str]
    state: pg.Col[bytes]

    __constraints__ = (
        pg.Unique(
            "originator_id",
            "originator_version",
            name="stored_event_row_originator_uq",
        ),
    )


class PgdormApplicationRecorder(ApplicationRecorder):
    """`eventsourcing` `ApplicationRecorder` with 1-RTT `UNNEST` append & keyset log."""

    def __init__(self, pool: pg.Pool, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._pool = pool
        self._loop = loop
        self.calls: list[str] = []

    async def setup(self) -> None:
        await self._pool.create_all(StoredEventRow)

    def _run[T](self, coro: Coroutine[Any, Any, T]) -> T:
        loop = self._loop
        if loop is None:
            raise RuntimeError("PgdormApplicationRecorder requires a running loop for sync calls.")
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    async def ainsert_events(self, stored_events: Sequence[StoredEvent]) -> list[int]:
        """Hero Moment: atomic multi-event append via 1-RTT `UNNEST ... RETURNING id`."""
        self.calls.append("insert_events")
        if not stored_events:
            return []
        rows = [
            StoredEventRow(
                originator_id=(
                    ev.originator_id
                    if isinstance(ev.originator_id, UUID)
                    else UUID(str(ev.originator_id))
                ),
                originator_version=ev.originator_version,
                topic=ev.topic,
                state=ev.state,
            )
            for ev in stored_events
        ]
        # --- doc:unnest_append ---
        try:
            inserted = await self._pool.all(
                pg.insert_many(StoredEventRow, rows).returning(StoredEventRow.stored_event_row_id)
            )
        except pg.UniqueViolationError as exc:
            raise IntegrityError(str(exc)) from exc
        return [int(r[0]) for r in inserted]
        # --- /doc:unnest_append ---

    async def aselect_events(
        self,
        originator_id: UUID | str,
        *,
        gt: int | None = None,
        lte: int | None = None,
        desc: bool = False,
        limit: int | None = None,
    ) -> list[StoredEvent]:
        self.calls.append("select_events")
        oid = originator_id if isinstance(originator_id, UUID) else UUID(str(originator_id))
        stmt = pg.select(StoredEventRow).where(StoredEventRow.originator_id == oid)
        if gt is not None:
            stmt = stmt.where(StoredEventRow.originator_version > gt)
        if lte is not None:
            stmt = stmt.where(StoredEventRow.originator_version <= lte)
        order = (
            StoredEventRow.originator_version.desc()
            if desc
            else StoredEventRow.originator_version.asc()
        )
        stmt = stmt.order_by(order)
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = await self._pool.all(stmt)
        return [
            StoredEvent(
                originator_id=r.originator_id,
                originator_version=r.originator_version,
                topic=r.topic,
                state=r.state,
            )
            for r in rows
        ]

    async def aselect_notifications(
        self,
        start: int | None,
        limit: int,
        stop: int | None = None,
        topics: Sequence[str] = (),
        *,
        inclusive_of_start: bool = True,
    ) -> list[Notification]:
        """Hero Moment: 1-RTT keyset-paginated notification log scan."""
        self.calls.append("select_notifications")
        stmt = pg.select(StoredEventRow)
        if start is not None:
            cond = (
                StoredEventRow.stored_event_row_id >= start
                if inclusive_of_start
                else StoredEventRow.stored_event_row_id > start
            )
            stmt = stmt.where(cond)
        if stop is not None:
            stmt = stmt.where(StoredEventRow.stored_event_row_id <= stop)
        if topics:
            stmt = stmt.where(StoredEventRow.topic.in_any(list(topics)))
        stmt = stmt.order_by(StoredEventRow.stored_event_row_id.asc()).limit(limit)
        rows = await self._pool.all(stmt)
        return [
            Notification(
                id=r.stored_event_row_id,
                originator_id=r.originator_id,
                originator_version=r.originator_version,
                topic=r.topic,
                state=r.state,
            )
            for r in rows
        ]

    async def amax_notification_id(self) -> int | None:
        self.calls.append("max_notification_id")
        rows = await self._pool.all(
            pg.select(StoredEventRow)
            .columns(StoredEventRow.stored_event_row_id)
            .order_by(StoredEventRow.stored_event_row_id.desc())
            .limit(1)
        )
        return int(rows[0][0]) if rows else None

    # Synchronous `ApplicationRecorder` ABC bridge for `eventsourcing.application.Application`.
    def insert_events(
        self, stored_events: Sequence[StoredEvent], **kwargs: Any
    ) -> Sequence[int] | None:
        _ = kwargs
        return self._run(self.ainsert_events(stored_events))

    def select_events(
        self,
        originator_id: UUID | str,
        *,
        gt: int | None = None,
        lte: int | None = None,
        desc: bool = False,
        limit: int | None = None,
    ) -> list[StoredEvent]:
        return self._run(self.aselect_events(originator_id, gt=gt, lte=lte, desc=desc, limit=limit))

    def select_notifications(
        self,
        start: int | None,
        limit: int,
        stop: int | None = None,
        topics: Sequence[str] = (),
        *,
        inclusive_of_start: bool = True,
    ) -> list[Notification]:
        return self._run(
            self.aselect_notifications(
                start, limit, stop=stop, topics=topics, inclusive_of_start=inclusive_of_start
            )
        )

    def max_notification_id(self) -> int | None:
        return self._run(self.amax_notification_id())

    def subscribe(
        self, gt: int | None = None, topics: Sequence[str] = ()
    ) -> Subscription[ApplicationRecorder]:
        raise NotImplementedError("Use aselect_notifications or Pool.listen for streaming.")

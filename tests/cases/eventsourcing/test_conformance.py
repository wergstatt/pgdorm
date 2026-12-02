"""Python eventsourcing ApplicationRecorder conformance contract against live PG 18."""

from uuid import uuid4

import pytest
from eventsourcing.persistence import IntegrityError, StoredEvent

from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.eventsourcing.recorder import PgdormApplicationRecorder
from tests.test_support.ladder import schema_pool

pytestmark = [pytest.mark.cases, pytest.mark.integration]


async def test_eventsourcing_conformance_unnest_append_keyset_and_concurrency(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """Verify 1-RTT UNNEST append, 1-RTT keyset notifications, topic filter, and IntegrityError."""
    async with schema_pool(pg_info, pg_db.schema) as pool:
        rec = PgdormApplicationRecorder(pool)
        await rec.setup()

        oid_a, oid_b = uuid4(), uuid4()
        batch = [
            StoredEvent(oid_a, 1, "Account.Opened", b'{"owner":"alice"}'),
            StoredEvent(oid_a, 2, "Account.Deposited", b'{"amount":100}'),
            StoredEvent(oid_b, 1, "Account.Opened", b'{"owner":"bob"}'),
        ]
        async with pool.trace() as tr_insert:
            ids = await rec.ainsert_events(batch)
        assert tr_insert.rtts == 1
        assert len(ids) == 3

        async with pool.trace() as tr_scan:
            opened = await rec.aselect_notifications(start=1, limit=10, topics=("Account.Opened",))
        assert tr_scan.rtts == 1
        assert len(opened) == 2

        desc_events = await rec.aselect_events(oid_a, desc=True, limit=1)
        assert [e.originator_version for e in desc_events] == [2]

        with pytest.raises(IntegrityError):
            await rec.ainsert_events([StoredEvent(oid_a, 2, "Account.Dup", b"{}")])

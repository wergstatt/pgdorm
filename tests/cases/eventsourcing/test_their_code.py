"""Rung 7: Real `eventsourcing.application.Application` aggregate lifecycle on `pgdorm`."""

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from eventsourcing.application import Application
from eventsourcing.domain import Aggregate, event
from eventsourcing.persistence import IntegrityError, StoredEvent

from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.eventsourcing.recorder import PgdormApplicationRecorder
from tests.test_support.ladder import error_text, record, schema_pool

pytestmark = [pytest.mark.cases, pytest.mark.integration]

CASE = Path(__file__).parent


class BankAccount(Aggregate):
    @event("Opened")
    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.balance = 0

    @event("Deposited")
    def deposit(self, amount: int) -> None:
        self.balance += amount


class BankApp(Application[UUID]):
    def __init__(self, recorder: PgdormApplicationRecorder) -> None:
        self._pgdorm_recorder = recorder
        super().__init__()

    def construct_recorder(self) -> Any:
        return self._pgdorm_recorder

    def open_account(self, owner: str) -> UUID:
        acc = BankAccount(owner)
        self.save(acc)
        return acc.id

    def deposit(self, account_id: UUID, amount: int) -> None:
        acc: BankAccount = self.repository.get(account_id)
        acc.deposit(amount)
        self.save(acc)

    def get_balance(self, account_id: UUID) -> int:
        acc: BankAccount = self.repository.get(account_id)
        return acc.balance


async def test_7_their_code(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Run real `eventsourcing.application.Application` on `PgdormApplicationRecorder`."""
    outcome: dict[str, object]
    try:
        loop = asyncio.get_running_loop()
        async with schema_pool(pg_info, pg_db.schema) as pool:
            recorder = PgdormApplicationRecorder(pool, loop=loop)
            await recorder.setup()

            def _run_app_flow() -> tuple[UUID, int, int]:
                app = BankApp(recorder)
                acc_id = app.open_account("Alice")
                app.deposit(acc_id, 50)
                app.deposit(acc_id, 75)
                balance = app.get_balance(acc_id)
                notifs = app.notification_log.select(start=1, limit=10)
                return acc_id, balance, len(notifs)

            acc_id, balance, notif_count = await asyncio.to_thread(_run_app_flow)
            assert balance == 125
            assert notif_count == 3

            # Hero Moment: 1-RTT UNNEST multi-event atomic append & 1-RTT keyset notification scan.
            async with pool.trace() as tr_insert:
                await recorder.ainsert_events(
                    [
                        StoredEvent(acc_id, 10, "BankAccount.Batch1", b'{"n":1}'),
                        StoredEvent(acc_id, 11, "BankAccount.Batch2", b'{"n":2}'),
                        StoredEvent(acc_id, 12, "BankAccount.Batch3", b'{"n":3}'),
                    ]
                )
            insert_rtts = tr_insert.rtts
            assert insert_rtts == 1

            async with pool.trace() as tr_scan:
                page = await recorder.aselect_notifications(start=1, limit=10)
            scan_rtts = tr_scan.rtts
            assert scan_rtts == 1
            assert len(page) == 6

            # Optimistic concurrency enforcement via UniqueViolationError -> IntegrityError.
            with pytest.raises(IntegrityError):
                await recorder.ainsert_events(
                    [StoredEvent(acc_id, 12, "BankAccount.Conflict", b"{}")]
                )

            outcome = {
                "status": "pass",
                "tasks_run": [
                    "BankApp.open_account('Alice')",
                    "BankApp.deposit(50) + deposit(75) -> balance=125",
                    "1-RTT UNNEST 3-event append + 1-RTT keyset notification scan",
                ],
                "insert_rtts": insert_rtts,
                "scan_rtts": scan_rtts,
                "recorder_methods_called": sorted(set(recorder.calls)),
            }
    except Exception as exc:
        outcome = {"status": "fail", "detail": error_text(exc, pg_db.schema)}
    record(CASE / "__captured__" / "ladder", "7_their_code", outcome, request)

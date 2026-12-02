"""FastAPI-Users upstream behavioral conformance contract against live PG 18."""

from uuid import uuid4

import pytest

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.fastapi_users.db import PgdormUserDatabase
from tests.test_support.ladder import schema_pool

pytestmark = [pytest.mark.cases, pytest.mark.integration]


class _RttRecorder:
    def __init__(self) -> None:
        self.flushes: list[pg.WireFlushInfo] = []

    def on_flush(self, event: pg.WireFlushInfo) -> None:
        self.flushes.append(event)

    @property
    def rtts(self) -> int:
        return len(self.flushes)

    def reset(self) -> None:
        self.flushes.clear()


@pytest.mark.asyncio
async def test_fastapi_users_conformance_crud_oauth_and_1rtt(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """FastAPI-Users `BaseUserDatabase` 8/8 contract: CRUD, OAuth2, and 1-RTT budgets."""
    async with schema_pool(pg_info, pg_db.schema) as pool:
        db = PgdormUserDatabase(pool)
        await db.setup()

        created = await db.create(
            {
                "id": uuid4(),
                "email": "Ada.Lovelace@Example.COM",
                "hashed_password": "hashed-pw-1",
                "is_active": True,
                "is_superuser": False,
                "is_verified": False,
            }
        )
        assert await db.get(created.id) == created
        assert await db.get(uuid4()) is None

        found = await db.get_by_email("ada.lovelace@example.com")
        assert found is not None
        assert found.id == created.id

        with pytest.raises(pg.UniqueViolationError):
            await db.create(
                {
                    "email": "Ada.Lovelace@Example.COM",
                    "hashed_password": "hashed-pw-2",
                }
            )

        updated = await db.update(created, {"is_verified": True, "email": "ada@example.org"})
        assert updated.is_verified is True
        assert updated.email == "ada@example.org"

        # OAuth2 link, lookup, and token update with explicit 1-RTT TelemetryHook proofs.
        rec = _RttRecorder()
        pool.set_telemetry(rec)
        try:
            rec.reset()
            linked = await db.add_oauth_account(
                updated,
                {
                    "oauth_name": "google",
                    "access_token": "tok-1",
                    "expires_at": 1_900_000_000,
                    "refresh_token": "ref-1",
                    "account_id": "sub-123",
                    "account_email": "ada@example.org",
                },
            )
            assert rec.rtts == 1
            assert len(linked.oauth_accounts) == 1
            assert linked.oauth_accounts[0].oauth_name == "google"

            rec.reset()
            by_oauth = await db.get_by_oauth_account("google", "sub-123")
            assert rec.rtts == 1
            assert by_oauth is not None
            assert by_oauth.id == updated.id
            assert await db.get_by_oauth_account("google", "missing") is None

            rec.reset()
            refreshed = await db.update_oauth_account(
                linked,
                linked.oauth_accounts[0],
                {"access_token": "tok-2", "refresh_token": "ref-2"},
            )
            assert rec.rtts == 1
            assert refreshed.oauth_accounts[0].access_token == "tok-2"
            assert refreshed.oauth_accounts[0].refresh_token == "ref-2"
        finally:
            pool.set_telemetry(None)

        await db.delete(updated)
        assert await db.get(created.id) is None
        assert await db.get_by_oauth_account("google", "sub-123") is None

"""Rung 7: Real FastAPI-Users auth, JWT login, OAuth2, and user management on pgdorm."""

# mypy: disable-error-code="type-var"
# (mypy does not unwrap descriptor `__get__`/`__set__` when checking TypeVar(bound=Protocol);
# `ty` validates `AuthUser` against `UserProtocol[UUID]` natively.)

from collections.abc import AsyncGenerator
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi_users import BaseUserManager, FastAPIUsers, UUIDIDMixin, schemas
from fastapi_users.authentication import AuthenticationBackend, BearerTransport, JWTStrategy

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.fastapi_users.db import AuthUser, PgdormUserDatabase
from tests.test_support.ladder import error_text, record, schema_pool

pytestmark = [pytest.mark.cases, pytest.mark.integration]

CASE = Path(__file__).parent
SECRET = "pgdorm-proving-grounds-jwt-secret"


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


class UserRead(schemas.BaseUser[UUID]):
    pass


class UserCreate(schemas.BaseUserCreate):
    pass


class UserUpdate(schemas.BaseUserUpdate):
    pass


class UserManager(UUIDIDMixin, BaseUserManager[AuthUser, UUID]):
    reset_password_token_secret = SECRET
    verification_token_secret = SECRET


def _build_app(db: PgdormUserDatabase) -> FastAPI:
    async def get_user_db() -> AsyncGenerator[PgdormUserDatabase]:
        yield db

    async def get_user_manager(
        user_db: PgdormUserDatabase = Depends(get_user_db),  # noqa: B008
    ) -> AsyncGenerator[UserManager]:
        yield UserManager(user_db)

    bearer = BearerTransport(tokenUrl="auth/jwt/login")

    def get_jwt_strategy() -> JWTStrategy[AuthUser, UUID]:
        return JWTStrategy(secret=SECRET, lifetime_seconds=3600)

    auth_backend = AuthenticationBackend(
        name="jwt", transport=bearer, get_strategy=get_jwt_strategy
    )
    fapi_users = FastAPIUsers[AuthUser, UUID](get_user_manager, [auth_backend])

    app = FastAPI()
    app.include_router(fapi_users.get_auth_router(auth_backend), prefix="/auth/jwt")
    app.include_router(fapi_users.get_register_router(UserRead, UserCreate), prefix="/auth")
    app.include_router(fapi_users.get_users_router(UserRead, UserUpdate), prefix="/users")
    return app


@pytest.mark.asyncio
async def test_7_their_code(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Exercise real FastAPI-Users register, JWT login, GET/PATCH /users/me, and 1-RTT OAuth2."""
    outcome: dict[str, object]
    try:
        async with schema_pool(pg_info, pg_db.schema) as pool:
            db = PgdormUserDatabase(pool)
            await db.setup()
            app = _build_app(db)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # 1. Register a new user
                r_reg = await client.post(
                    "/auth/register",
                    json={"email": "alice@example.com", "password": "secret-password-123"},
                )
                assert r_reg.status_code == 201
                user_id = r_reg.json()["id"]

                # 2. Duplicate registration rejected with 400
                r_dup = await client.post(
                    "/auth/register",
                    json={"email": "ALICE@example.com", "password": "other-password-456"},
                )
                assert r_dup.status_code == 400

                # 3. JWT login
                r_login = await client.post(
                    "/auth/jwt/login",
                    data={"username": "alice@example.com", "password": "secret-password-123"},
                )
                assert r_login.status_code == 200
                token = r_login.json()["access_token"]
                headers = {"Authorization": f"Bearer {token}"}

                # 4. Authenticated GET /users/me
                r_me = await client.get("/users/me", headers=headers)
                assert r_me.status_code == 200
                assert r_me.json()["id"] == user_id

                # 5. Authenticated PATCH /users/me
                r_patch = await client.patch(
                    "/users/me", json={"email": "alice.new@example.com"}, headers=headers
                )
                assert r_patch.status_code == 200
                assert r_patch.json()["email"] == "alice.new@example.com"

            # 6. Full OAuth2 link, 1-RTT lookup, and 1-RTT token refresh with TelemetryHook
            user = await db.get(UUID(user_id))
            assert user is not None

            rec = _RttRecorder()
            pool.set_telemetry(rec)
            try:
                rec.reset()
                linked = await db.add_oauth_account(
                    user,
                    {
                        "oauth_name": "github",
                        "access_token": "gho_initial_token",
                        "expires_at": 1_900_000_000,
                        "refresh_token": "ghr_initial_refresh",
                        "account_id": "gh-42",
                        "account_email": "alice.new@example.com",
                    },
                )
                add_oauth_rtts = rec.rtts
                assert add_oauth_rtts == 1
                assert len(linked.oauth_accounts) == 1
                assert linked.oauth_accounts[0].account_id == "gh-42"

                rec.reset()
                found_by_oauth = await db.get_by_oauth_account("github", "gh-42")
                get_oauth_rtts = rec.rtts
                assert get_oauth_rtts == 1
                assert found_by_oauth is not None
                assert found_by_oauth.id == user.id

                rec.reset()
                refreshed = await db.update_oauth_account(
                    linked,
                    linked.oauth_accounts[0],
                    {"access_token": "gho_refreshed_token", "expires_at": 1_950_000_000},
                )
                update_oauth_rtts = rec.rtts
                assert update_oauth_rtts == 1
                assert refreshed.oauth_accounts[0].access_token == "gho_refreshed_token"
            finally:
                pool.set_telemetry(None)

            outcome = {
                "status": "pass",
                "tasks_run": [
                    "POST /auth/register",
                    "POST /auth/register (duplicate 400)",
                    "POST /auth/jwt/login",
                    "GET /users/me",
                    "PATCH /users/me",
                    "OAuth2 add_oauth_account (1 RTT)",
                    "OAuth2 get_by_oauth_account (1 RTT)",
                    "OAuth2 update_oauth_account (1 RTT)",
                ],
                "db_methods_called": sorted(set(db.calls)),
                "rtts": {
                    "add_oauth_account": add_oauth_rtts,
                    "get_by_oauth_account": get_oauth_rtts,
                    "update_oauth_account": update_oauth_rtts,
                },
            }
    except Exception as exc:
        outcome = {"status": "fail", "detail": error_text(exc, pg_db.schema)}
    record(CASE / "__captured__" / "ladder", "7_their_code", outcome, request)

"""FastAPI-Users `BaseUserDatabase` backed by typed `pgdorm` tables."""

# mypy: disable-error-code="type-var"
# (mypy does not unwrap descriptor `__get__`/`__set__` when checking TypeVar(bound=Protocol);
# `ty` validates `AuthUser` against `UserProtocol[UUID]` natively.)

from typing import Any
from uuid import UUID, uuid4

from fastapi_users.db import BaseUserDatabase

import pgdorm as pg

_OAUTH_ACCOUNTS: dict[UUID, list[OAuthAccount]] = {}


# --- doc:models ---
class AuthUser(pg.Table):
    auth_user_id: pg.Col[UUID] = pg.pk()
    email: pg.Col[str] = pg.col(unique=True)
    hashed_password: pg.Col[str] = pg.col()
    is_active: pg.Col[bool] = pg.col(default=True)
    is_superuser: pg.Col[bool] = pg.col(default=False)
    is_verified: pg.Col[bool] = pg.col(default=False)

    @property
    def id(self) -> UUID:
        return self.auth_user_id

    @id.setter
    def id(self, value: UUID) -> None:
        self.auth_user_id = value

    @property
    def oauth_accounts(self) -> list[OAuthAccount]:
        return _OAUTH_ACCOUNTS.setdefault(self.auth_user_id, [])

    @oauth_accounts.setter
    def oauth_accounts(self, value: list[OAuthAccount]) -> None:
        _OAUTH_ACCOUNTS[self.auth_user_id] = value


class OAuthAccount(pg.Table):
    o_auth_account_id: pg.Col[UUID] = pg.pk()
    auth_user_id: pg.Col[UUID] = pg.fk(AuthUser, on_delete=pg.enums.OnDelete.CASCADE)
    oauth_name: pg.Col[str] = pg.col()
    access_token: pg.Col[str] = pg.col()
    expires_at: pg.Col[int | None] = pg.col(default=None)
    refresh_token: pg.Col[str | None] = pg.col(default=None)
    account_id: pg.Col[str] = pg.col()
    account_email: pg.Col[str] = pg.col()

    @property
    def id(self) -> UUID:
        return self.o_auth_account_id

    @id.setter
    def id(self, value: UUID) -> None:
        self.o_auth_account_id = value


# --- /doc:models ---


class PgdormUserDatabase(BaseUserDatabase[AuthUser, UUID]):
    """Async FastAPI-Users database adapter powered by `pgdorm`."""

    def __init__(self, pool: pg.Pool) -> None:
        self._pool = pool
        self.calls: list[str] = []

    async def setup(self) -> None:
        await self._pool.create_all(AuthUser, OAuthAccount)

    async def get(self, id: UUID) -> AuthUser | None:
        self.calls.append("get")
        return await self._pool.one_or_none(pg.select(AuthUser).where(AuthUser.auth_user_id == id))

    async def get_by_email(self, email: str) -> AuthUser | None:
        self.calls.append("get_by_email")
        return await self._pool.one_or_none(pg.select(AuthUser).where(AuthUser.email.ilike(email)))

    async def get_by_oauth_account(self, oauth: str, account_id: str) -> AuthUser | None:
        self.calls.append("get_by_oauth_account")
        return await self._pool.one_or_none(
            pg.select(AuthUser)
            .join(OAuthAccount)
            .where((OAuthAccount.oauth_name == oauth) & (OAuthAccount.account_id == account_id))
        )

    async def create(self, create_dict: dict[str, Any]) -> AuthUser:
        self.calls.append("create")
        row = AuthUser(
            auth_user_id=create_dict.get("id") or uuid4(),
            email=str(create_dict["email"]),
            hashed_password=str(create_dict["hashed_password"]),
            is_active=bool(create_dict.get("is_active", True)),
            is_superuser=bool(create_dict.get("is_superuser", False)),
            is_verified=bool(create_dict.get("is_verified", False)),
        )
        return await self._pool.one(pg.insert(AuthUser).values(row).returning(AuthUser))

    async def update(self, user: AuthUser, update_dict: dict[str, Any]) -> AuthUser:
        self.calls.append("update")
        allowed = {"email", "hashed_password", "is_active", "is_superuser", "is_verified"}
        sets = {k: v for k, v in update_dict.items() if k in allowed}
        if not sets:
            return user
        return await self._pool.one(
            pg.update(AuthUser)
            .set(**sets)
            .where(AuthUser.auth_user_id == user.auth_user_id)
            .returning(AuthUser)
        )

    async def delete(self, user: AuthUser) -> None:
        self.calls.append("delete")
        _OAUTH_ACCOUNTS.pop(user.auth_user_id, None)
        await self._pool.execute(
            pg.delete(AuthUser).where(AuthUser.auth_user_id == user.auth_user_id)
        )

    async def add_oauth_account(  # ty: ignore[incompatible-method-override]
        self, user: AuthUser, create_dict: dict[str, Any]
    ) -> AuthUser:
        self.calls.append("add_oauth_account")
        expires_raw = create_dict.get("expires_at")
        refresh_raw = create_dict.get("refresh_token")
        account = OAuthAccount(
            o_auth_account_id=create_dict.get("id") or uuid4(),
            auth_user_id=user.auth_user_id,
            oauth_name=str(create_dict["oauth_name"]),
            access_token=str(create_dict["access_token"]),
            expires_at=int(expires_raw) if expires_raw is not None else None,
            refresh_token=str(refresh_raw) if refresh_raw is not None else None,
            account_id=str(create_dict["account_id"]),
            account_email=str(create_dict["account_email"]),
        )
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.add(pg.insert(OAuthAccount).values(account))
            accounts_handle = pipe.add(
                pg.select(OAuthAccount)
                .where(OAuthAccount.auth_user_id == user.auth_user_id)
                .order_by(OAuthAccount.oauth_name.asc(), OAuthAccount.account_id.asc())
            )
        user.oauth_accounts = accounts_handle.all()
        return user

    async def update_oauth_account(  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        self,
        user: AuthUser,
        oauth_account: OAuthAccount,
        update_dict: dict[str, Any],
    ) -> AuthUser:
        self.calls.append("update_oauth_account")
        allowed = {
            "oauth_name",
            "access_token",
            "expires_at",
            "refresh_token",
            "account_id",
            "account_email",
        }
        sets = {k: v for k, v in update_dict.items() if k in allowed}
        if not sets:
            return user
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.add(
                pg.update(OAuthAccount)
                .set(**sets)
                .where(OAuthAccount.o_auth_account_id == oauth_account.o_auth_account_id)
            )
            accounts_handle = pipe.add(
                pg.select(OAuthAccount)
                .where(OAuthAccount.auth_user_id == user.auth_user_id)
                .order_by(OAuthAccount.oauth_name.asc(), OAuthAccount.account_id.asc())
            )
        user.oauth_accounts = accounts_handle.all()
        return user

# FastAPI-Users on pgdorm — Zero SQLAlchemy, Zero `greenlet`, 1-RTT OAuth2 & JWT

[← Proving Grounds](index.md) · [FastAPI-Users on GitHub ↗](https://github.com/fastapi-users/fastapi-users) · **Tests:** [`tests/cases/fastapi_users/`](../../tests/cases/fastapi_users/)

## The Problem

[FastAPI-Users](https://fastapi-users.github.io/fastapi-users/) (MIT) is the standard batteries-included authentication library for FastAPI, but its default PostgreSQL adapter (`fastapi-users-db-sqlalchemy`) drags in `sqlalchemy[asyncio]`, `greenlet`, `AsyncSession`, `expire_on_commit=False`, and `lazy="joined"` relationship traps (`results.unique().scalar_one_or_none()`, `MissingGreenlet` during Pydantic serialization, and 3-RTT `session.refresh()` + `commit()` + `session.refresh()` on OAuth account links).

`pgdorm` drops directly into FastAPI-Users' `BaseUserDatabase` protocol via [`PgdormUserDatabase`](../../tests/cases/fastapi_users/db.py) — implementing **all 8/8 `BaseUserDatabase` methods** on two slot-backed `pg.Table` models (`AuthUser` and `OAuthAccount`) with zero wrapper dataclasses, zero SQLAlchemy, and zero `greenlet`.

## Direct Slot-Backed Models (Zero Wrapper Boilerplate)

With `@property def id`, `AuthUser` and `OAuthAccount` keep strict `<table_name>_id` primary keys while satisfying FastAPI-Users' `UserOAuthProtocol` and `OAuthAccountProtocol` directly — no `_to_user()` mapping layer and no `__dict__` overhead.

> [!WARNING]
> **Test-harness caveat (`_OAUTH_ACCOUNTS`):** `FastAPI-Users` mutates `user.oauth_accounts` as a Python list attribute on the model object. Because `pg.Table` models are `__slots__`-backed, the conformance adapter below stores that transient list in a module-level dict `_OAUTH_ACCOUNTS` solely to satisfy the upstream test protocol. **Do not copy `_OAUTH_ACCOUNTS` into production** — in a real app, load `(user, oauth_accounts)` explicitly via `pool.split_load(...)` or wrap them in a per-request dataclass.

<!-- dorm:test-code tests/cases/fastapi_users/db.py#models -->
```python title="tests/cases/fastapi_users/db.py · models"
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
```
<!-- /dorm:test-code -->

## Before vs After: 1-RTT OAuth Link (`add_oauth_account`)

### Before (`fastapi-users-db-sqlalchemy` — 3 RTTs)

<!-- dorm:foreign reason="Upstream fastapi-users-db-sqlalchemy comparison" -->
```python
# Upstream SQLAlchemy adapter: 3 network round trips per OAuth link
async def add_oauth_account(self, user: UOAP, create_dict: dict[str, Any]) -> UOAP:
    await self.session.refresh(user)          # RTT 1: reload user + joined accounts
    oauth_account = self.oauth_account_table(**create_dict)
    self.session.add(oauth_account)
    user.oauth_accounts.append(oauth_account)
    self.session.add(user)
    await self.session.commit()               # RTT 2: INSERT + COMMIT
    await self.session.refresh(user)          # RTT 3: reload user + joined accounts
    return user
```
<!-- /dorm:foreign -->

### After (`pgdorm` — 1 RTT via `tx.pipeline(commit=True)`)

<!-- dorm:test-code tests/cases/fastapi_users/db.py#PgdormUserDatabase.add_oauth_account -->
```python title="tests/cases/fastapi_users/db.py · PgdormUserDatabase.add_oauth_account"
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
```
<!-- /dorm:test-code -->

**What crosses the wire (1 `Sync`, `tr.rtts == 1`):**

```sql
-- Frame 1: BEGIN (lazy, fused)
-- Frame 2: INSERT INTO "oauth_account" (...) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
-- Frame 3: SELECT "id", "user_id", "oauth_name", ... FROM "oauth_account"
--          WHERE "user_id" = $1 ORDER BY "oauth_name" ASC, "account_id" ASC
-- Frame 4: COMMIT + single Sync  ==>  1 RTT (verified via TelemetryHook)
```

## Before vs After: 1-RTT OAuth Lookup (No `AsyncSession`, No `greenlet`, No `.unique()`)

### Before (`fastapi-users-db-sqlalchemy`)

<!-- dorm:foreign reason="Upstream fastapi-users-db-sqlalchemy comparison" -->
```python
# Requires sqlalchemy[asyncio] + greenlet + expire_on_commit=False.
# Forgetting .unique() on joined eager loads crashes at runtime;
# touching an unloaded relationship in Pydantic raises MissingGreenlet.
async def get_by_oauth_account(self, oauth: str, account_id: str) -> UP | None:
    statement = (
        select(self.user_table)
        .join(self.oauth_account_table)
        .where(self.oauth_account_table.oauth_name == oauth)
        .where(self.oauth_account_table.account_id == account_id)
    )
    results = await self.session.execute(statement)
    return results.unique().scalar_one_or_none()
```
<!-- /dorm:foreign -->

### After (`pgdorm` — 4-Line Typed `JOIN`, 1 RTT)

<!-- dorm:test-code tests/cases/fastapi_users/db.py#PgdormUserDatabase.get_by_oauth_account -->
```python title="tests/cases/fastapi_users/db.py · PgdormUserDatabase.get_by_oauth_account"
async def get_by_oauth_account(self, oauth: str, account_id: str) -> AuthUser | None:
    self.calls.append("get_by_oauth_account")
    return await self._pool.one_or_none(
        pg.select(AuthUser)
        .join(OAuthAccount)
        .where((OAuthAccount.oauth_name == oauth) & (OAuthAccount.account_id == account_id))
    )
```
<!-- /dorm:test-code -->

No `AsyncSession`, no `greenlet`, no `.unique()`, and no `MissingGreenlet` — just a single prepared `JOIN` backed by `auto_index_fk = True` on `oauth_account(user_id)`.

## The Adoption Ladder

<!-- dorm:case-ladder fastapi_users -->
| Status | Rung | Today | Blocked by |
| :---: | :--- | :--- | :--- |
| ✅ | Audit the live schema | 2 tables; left untouched: nothing | — |
| ✅ | Bind models to the live schema, zero DDL | 0 planned DDL operations | — |
| ✅ | Build a fresh database from the models alone | 2 DDL ops applied cleanly | — |
| ✅ | Assimilate onto pgdorm conventions | 2 tables assimilated cleanly (0 residual ops) | — |
| ✅ | Run real FastAPI-Users auth, JWT & OAuth2 on pgdorm | All 8/8 BaseUserDatabase methods, 5 JWT endpoints & 1-RTT OAuth2 verified end-to-end | — |
<!-- /dorm:case-ladder -->

## Everything Else

<!-- dorm:case-links fastapi_users -->
- [Adoption ladder tests](../../tests/cases/fastapi_users/test_ladder.py)
- [Data-path ports](../../tests/cases/fastapi_users/db.py)
- [Upstream's own code on pgdorm](../../tests/cases/fastapi_users/test_their_code.py)
- [Captured ladder outcomes](../../tests/cases/fastapi_users/__captured__/ladder.json)
<!-- /dorm:case-links -->

---

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← LangGraph Store](langgraph-store.md) | [APScheduler 4 →](apscheduler.md) |
<!-- /dorm:nav -->

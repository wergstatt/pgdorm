"""Deterministic unit tests for role catalog introspection and concurrent role races."""

import importlib
from typing import Any, cast

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import Privilege

pytestmark = pytest.mark.unit


def test_build_and_parse_role_and_grant_rows_edge_cases() -> None:
    from_pg_objects = importlib.import_module("pgdorm.migrate._catalog._from_pg_objects")

    selects_with_schema = from_pg_objects._build_role_and_grant_selects(
        ("workspace",), frozenset({"missing_role_a", "missing_role_b"})
    )
    assert len(selects_with_schema) == 6

    selects_no_schema = from_pg_objects._build_role_and_grant_selects(
        (), frozenset({"missing_role_c"})
    )
    assert len(selects_no_schema) == 1

    roles, grants = from_pg_objects._parse_roles_and_grants_rows(
        [[], [], [], [], []],
        target_rels=(),
        tracked_roles=frozenset({"missing_role_a", "missing_role_b"}),
    )
    assert roles == ()
    assert grants == ()

    roles_only, grants_only = from_pg_objects._parse_roles_and_grants_rows(
        [[("existing_role",)]],
        target_rels=(),
        tracked_roles=frozenset({"existing_role"}),
    )
    assert [r.name for r in roles_only] == ["existing_role"]
    assert grants_only == ()

    # PUBLIC-only grants must still be parsed when no named roles exist.
    pub_roles, pub_grants = from_pg_objects._parse_roles_and_grants_rows(
        [[], [], [("workspace", ["=U/owner"])], [], []],
        target_rels=(),
        tracked_roles=frozenset({"PUBLIC"}),
    )
    assert pub_roles == ()
    assert len(pub_grants) == 1
    assert pub_grants[0].role == "PUBLIC"
    assert pub_grants[0].privileges == (Privilege.USAGE,)

    # 4-element rows_list (without default ACL rowset) still parses relation grants at index 3.
    r4, g4 = from_pg_objects._parse_roles_and_grants_rows(
        [
            [("app_reader",)],
            [],
            [],
            [("public", "account", "r", ["app_reader=r/owner"])],
        ],
        target_rels=(("public", "account"),),
        tracked_roles=frozenset({"app_reader"}),
    )
    assert [r.name for r in r4] == ["app_reader"]
    assert len(g4) == 1
    assert g4[0].table == "account"
    assert g4[0].privileges == (Privilege.SELECT,)


class _FakePgError(pgd.errors.PostgresError):
    def __init__(
        self,
        sqlstate: str,
        message: str = "",
        constraint_name: str | None = None,
    ) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate
        self.message = message
        self.constraint_name = constraint_name


class _RaisingRolePool:
    def __init__(self, exc: Exception | None) -> None:
        self._exc = exc
        self.calls = 0

    async def _execute_ddl(self, _ddl: object) -> None:
        self.calls += 1
        if self._exc is not None:
            raise self._exc


async def test_duplicate_role_error_tolerates_42710_and_pg_authid_23505_race() -> None:
    batch_mod = importlib.import_module("pgdorm.migrate._exec._batch")
    is_dup = batch_mod.is_duplicate_role_error
    run_role = batch_mod.run_idempotent_create_role
    from pgdorm.query._internal import CompiledDdl

    ddl = CompiledDdl.create_role("concurrent_worker_role")

    assert is_dup(_FakePgError("42710", 'role "x" already exists')) is True
    assert (
        is_dup(
            _FakePgError(
                "23505",
                "duplicate key value violates unique constraint",
                constraint_name="pg_authid_rolname_index",
            )
        )
        is True
    )
    assert (
        is_dup(
            _FakePgError(
                "23505",
                'duplicate key value violates unique constraint "pg_authid_rolname_index"',
            )
        )
        is True
    )
    assert (
        is_dup(
            _FakePgError(
                "23505",
                "duplicate key value",
                constraint_name="other_unique_idx",
            )
        )
        is False
    )
    assert is_dup(_FakePgError("42501", "permission denied")) is False

    # Tolerated concurrent 23505 does not raise; unrelated 23505 re-raises.
    ok_pool = _RaisingRolePool(
        _FakePgError("23505", "dup", constraint_name="pg_authid_rolname_index")
    )
    await run_role(ok_pool, ddl)
    assert ok_pool.calls == 1

    bad_pool = _RaisingRolePool(_FakePgError("23505", "dup", constraint_name="some_other_idx"))
    with pytest.raises(pgd.errors.PostgresError):
        await run_role(bad_pool, ddl)

    # apply_ddl pipelines DDL with cacheable=False so utility DDL is never prepared.
    from collections.abc import AsyncGenerator
    from contextlib import asynccontextmanager

    apply_mod = importlib.import_module("pgdorm.migrate._exec._apply_ddl")
    enqueued_cqs: list[Any] = []
    added_preludes: list[object] = []

    class _FakePipe:
        def add(self, stmt: object) -> object:
            added_preludes.append(stmt)
            return None

        def _enqueue(self, _stmt: object, cq: object, *, with_handle: bool = True) -> None:
            _ = with_handle
            enqueued_cqs.append(cq)

    class _FakeTx:
        @asynccontextmanager
        async def pipeline(self, *, commit: bool = False) -> AsyncGenerator[_FakePipe]:
            assert commit is True
            yield _FakePipe()

    class _FakeBatchPool(pgd.Pool):
        def __init__(self) -> None:
            self._search_path = "public"

        @asynccontextmanager
        async def transaction(self, *_a: object, **_kw: object) -> AsyncGenerator[_FakeTx]:
            yield _FakeTx()

    await apply_mod.apply_ddl(
        _FakeBatchPool(),
        pgdm.CreateSchema(schema="demo_s1"),
        pgdm.CreateSchema(schema="demo_s2"),
        schema="public",
    )
    assert len(added_preludes) == 1
    assert len(enqueued_cqs) == 2
    assert all(cq.cacheable is False for cq in enqueued_cqs)

    # _configure_non_tx_session captures and sets timeouts; _reset_non_tx_session restores them.
    non_tx_mod = importlib.import_module("pgdorm.migrate._exec._non_tx")
    policy_mod = importlib.import_module("pgdorm.migrate._exec._policy")
    set_configs: list[tuple[str, str]] = []
    fail_next = False

    class _FakeConnObj:
        is_closed = False
        poisoned = False

        async def execute_batch(self, stmts: list[object], **_kw: object) -> list[object]:
            if fail_next:
                raise RuntimeError("closed during reset")
            for s in stmts:
                params = getattr(s, "params", ())
                if len(params) >= 2:
                    set_configs.append((str(params[0]), str(params[1])))
            return [object() for _ in stmts]

    class _FakeEng:
        pool_mode = pgd.enums.PoolMode.DIRECT
        search_path_sql = None
        record_flush = None

        async def acquire(self) -> _FakeConnObj:
            return _FakeConnObj()

        def release(self, _c: object) -> None:
            return None

    class _FakeStepPool:
        _engine = _FakeEng()
        search_path = "public"

        async def one(self, _q: object) -> tuple[int, None, str, str, str]:
            return (4242, None, "0", "0", "pytest")

    ledger_mod = importlib.import_module("pgdorm.migrate._exec._ledger")
    fake_lease = ledger_mod.MigrationLease(
        rec_id=7, target_schema="public", owner="unit", lease_seconds=60
    )
    fake_step_pool = cast(Any, _FakeStepPool())
    pid, b_start, orig_lock, orig_stmt, orig_app = await non_tx_mod._configure_non_tx_session(
        fake_step_pool,
        fake_lease,
        policy_mod.LockPolicy(lock_timeout="1s", statement_timeout="5s"),
    )
    assert (pid, b_start, orig_lock, orig_stmt, orig_app) == (4242, None, "0", "0", "pytest")
    assert ("lock_timeout", "1s") in set_configs
    assert ("statement_timeout", "5s") in set_configs
    assert ("application_name", "pgdorm:mig:7") in set_configs

    await non_tx_mod._reset_non_tx_session(fake_step_pool, orig_lock, orig_stmt, orig_app)
    assert ("lock_timeout", "0") in set_configs
    assert ("statement_timeout", "0") in set_configs
    assert ("application_name", "pytest") in set_configs

    fail_next = True
    await non_tx_mod._reset_non_tx_session(fake_step_pool, orig_lock, orig_stmt, orig_app)


def test_roles_from_ops() -> None:
    policy_mod = importlib.import_module("pgdorm.migrate._exec._policy")
    roles_from_ops = policy_mod.roles_from_ops

    ops = (
        pgdm.CreateRole(name="app_user"),
        pgdm.GrantRole(role="app_user", grantee="app_writer"),
        pgdm.RevokeRole(role="app_auditor", grantee="app_writer"),
        pgdm.GrantTable(table="account", role="app_reader", privileges=(Privilege.SELECT,)),
        pgdm.GrantSchema(schema="public", role="PUBLIC", privileges=(Privilege.USAGE,)),
        pgdm.CreatePolicy(
            table="account",
            policy=pgdm.PolicySnapshot(
                name="p_read",
                roles=("PUBLIC", "app_policy_role"),
                using_sql="true",
            ),
        ),
        pgdm.AnalyzeTable(table="account"),
    )
    extracted = roles_from_ops(ops)
    assert extracted == ("app_auditor", "app_policy_role", "app_reader", "app_user")

"""Deterministic unit tests for missing-role catalog introspection and batch flushing."""

import importlib
from collections.abc import Sequence

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import Privilege
from pgdorm.migrate._catalog import MigrationStep, QueryAction

pytestmark = pytest.mark.unit


class _RecordingRustTx:
    def __init__(self, responses: Sequence[list[tuple[object, ...]]] | None = None) -> None:
        self.calls: list[tuple[tuple[object, ...], bool]] = []
        self._responses = list(responses or ())

    async def execute_pipeline(
        self,
        batch: Sequence[object],
        *,
        commit: bool = False,
        hydrate_classes: Sequence[object] | None = None,
    ) -> list[tuple[list[tuple[object, ...]], int]]:
        _ = hydrate_classes
        self.calls.append((tuple(batch), commit))
        if self._responses:
            return [(self._responses.pop(0) if self._responses else [], 0) for _ in batch]
        return [([], 0) for _ in batch]


def _make_stub_tx(
    responses: Sequence[list[tuple[object, ...]]] | None = None,
) -> tuple[pgd.Transaction, _RecordingRustTx]:
    recorder = _RecordingRustTx(responses)
    tx = pgd.Transaction(recorder)  # ty: ignore[invalid-argument-type]
    return tx, recorder


def test_build_and_parse_role_and_grant_rows_edge_cases() -> None:
    from_pg_objects = importlib.import_module("pgdorm.migrate._catalog._from_pg_objects")

    selects_with_schema = from_pg_objects._build_role_and_grant_selects(
        ("workspace",), frozenset({"missing_role_a", "missing_role_b"})
    )
    assert len(selects_with_schema) == 5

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


async def test_flush_batch_skips_empty_batch_and_executes_nonempty_batch() -> None:
    batch_mod = importlib.import_module("pgdorm.migrate._exec._batch")
    flush_batch = batch_mod._flush_batch

    tx, recorder = _make_stub_tx()
    action = (
        pgdm.compile_plan(
            (
                pgdm.SyncTypeTable(
                    table="status_type",
                    pk_column="status_type_id",
                    pk_pg_type="integer",
                    seeds=(("1", "a"),),
                ),
            ),
            schema="public",
        )
        .steps[0]
        .action
    )
    assert isinstance(action, QueryAction)
    compiled = action.query
    empty_batch: list[object] = [compiled]
    empty_batch.clear()
    empty_owners: list[tuple[int, MigrationStep] | None] = []
    await flush_batch(tx, empty_batch, empty_owners)
    assert recorder.calls == []
    assert empty_batch == []
    assert empty_owners == []

    pending_batch: list[object] = [compiled]
    pending_owners: list[tuple[int, MigrationStep] | None] = [None]
    await flush_batch(tx, pending_batch, pending_owners)
    assert recorder.calls == [((compiled,), False)]
    assert pending_batch == []
    assert pending_owners == []


class _FakePgError(pgd.PostgresError):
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
    with pytest.raises(pgd.PostgresError):
        await run_role(bad_pool, ddl)


def test_roles_from_ops_and_managed_scope_role_names() -> None:
    verify_mod = importlib.import_module("pgdorm.migrate._exec._verify")
    policy_mod = importlib.import_module("pgdorm.migrate._exec._policy")
    roles_from_ops = verify_mod.roles_from_ops
    managed_scope_cls = policy_mod.ManagedScope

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
    assert extracted == ("app_auditor", "app_policy_role", "app_reader", "app_user", "app_writer")

    scope = managed_scope_cls(
        target_schema="public",
        tables=(),
        roles=(pgd.Role("app_user"), pgd.Role("app_extra")),
        extra_role_names=extracted,
    )
    assert scope.role_names == (
        "app_user",
        "app_extra",
        "app_auditor",
        "app_policy_role",
        "app_reader",
        "app_writer",
    )

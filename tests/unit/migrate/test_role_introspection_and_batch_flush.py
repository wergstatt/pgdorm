"""Deterministic unit tests for missing-role catalog introspection and batch flushing."""

import importlib
from collections.abc import Sequence

import pytest

import pgdorm as pg
from pgdorm.migrate._catalog import MigrationStep
from pgdorm.query import compile_statement

pytestmark = pytest.mark.unit


class _RecordingRustTx:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[object, ...], bool]] = []

    async def execute_pipeline(
        self,
        batch: Sequence[object],
        *,
        commit: bool = False,
        hydrate_classes: Sequence[object] | None = None,
    ) -> list[tuple[list[tuple[object, ...]], int]]:
        _ = hydrate_classes
        self.calls.append((tuple(batch), commit))
        return [([], 0) for _ in batch]


def _make_stub_tx() -> tuple[pg.Transaction, _RecordingRustTx]:
    recorder = _RecordingRustTx()
    tx = pg.Transaction(recorder)  # ty: ignore[invalid-argument-type]
    return tx, recorder


async def test_introspect_roles_and_grants_returns_empty_when_no_tracked_roles_exist() -> None:
    from_pg_objects = importlib.import_module("pgdorm.migrate._catalog._from_pg_objects")
    introspect = from_pg_objects._introspect_roles_and_grants

    tx, recorder = _make_stub_tx()
    assert await introspect(
        tx, existing_schemas=("workspace",), target_rels=(), tracked_roles=frozenset()
    ) == ((), ())
    assert recorder.calls == []

    roles, grants = await introspect(
        tx,
        existing_schemas=("workspace",),
        target_rels=(),
        tracked_roles=frozenset({"missing_role_a", "missing_role_b"}),
    )
    assert roles == ()
    assert grants == ()
    assert len(recorder.calls) == 1
    assert len(recorder.calls[0][0]) == 4
    assert recorder.calls[0][1] is False

    roles_no_schema, grants_no_schema = await introspect(
        tx,
        existing_schemas=(),
        target_rels=(),
        tracked_roles=frozenset({"missing_role_c"}),
    )
    assert roles_no_schema == ()
    assert grants_no_schema == ()
    assert len(recorder.calls) == 2
    assert len(recorder.calls[1][0]) == 1


async def test_flush_batch_skips_empty_batch_and_executes_nonempty_batch() -> None:
    batch_mod = importlib.import_module("pgdorm.migrate._exec._batch")
    flush_batch = batch_mod._flush_batch

    tx, recorder = _make_stub_tx()
    compiled = compile_statement(pg.select_expr(pg.lit(1)))
    empty_batch = [compiled]
    empty_batch.clear()
    empty_owners: list[tuple[int, MigrationStep] | None] = []
    await flush_batch(tx, empty_batch, empty_owners)
    assert recorder.calls == []
    assert empty_batch == []
    assert empty_owners == []

    pending_batch = [compiled]
    pending_owners: list[tuple[int, MigrationStep] | None] = [None]
    await flush_batch(tx, pending_batch, pending_owners)
    assert recorder.calls == [((compiled,), False)]
    assert pending_batch == []
    assert pending_owners == []

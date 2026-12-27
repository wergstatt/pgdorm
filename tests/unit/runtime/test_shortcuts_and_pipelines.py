"""Unit tests for shared get/exists/scalar/insert/update shortcut builders and PipeHandle."""

import asyncio
import importlib
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.runtime import PipeHandle
from tests.test_support.dorm import (
    DoorEvent,
    FrontDeskNote,
    Guest,
    Region,
    Room,
    SecurityAlert,
    SecurityDeskLog,
    Species,
    SpeciesType,
    StageGuestFeed,
)

pytestmark = pytest.mark.unit


@dataclass(frozen=True, kw_only=True, slots=True)
class _GuestSummary:
    guest_id: int
    email: str


def test_prepare_get_query_validation_and_template_caching() -> None:
    sc = importlib.import_module("pgdorm.runtime._primitives._shortcuts")

    # Single-column PK (cached across calls)
    tbl1, _, q1 = sc.prepare_get_query(Guest, 1, search_path=None)
    tbl2, _, q2 = sc.prepare_get_query(Guest, 2, search_path=None)
    assert tbl1 is Guest
    assert tbl2 is Guest
    assert q1.sql == q2.sql
    assert "WHERE guest_id = $1" in q1.sql

    # BoundCol single-column PK and inline unique=True (cached)
    tbl_pk, _, q_pk = sc.prepare_get_query(Guest.guest_id, 5, search_path=None)
    assert tbl_pk is Guest
    assert "WHERE guest_id = $1" in q_pk.sql
    tbl_uq, _, q_uq1 = sc.prepare_get_query(Guest.email, "a@b.org", search_path=None)
    _, _, q_uq2 = sc.prepare_get_query(Guest.email, "c@d.org", search_path=None)
    assert tbl_uq is Guest
    assert q_uq1.sql == q_uq2.sql
    assert "WHERE email = $1" in q_uq1.sql

    # Validation guardrails
    with pytest.raises(pgd.QueryBuildError, match="cannot look up NULL"):
        sc.prepare_get_query(Guest, None, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="cannot look up NULL"):
        sc.prepare_get_query(Guest.email, None, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="single-column primary key"):
        sc.prepare_get_query(DoorEvent, 1, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="single-column primary key"):
        sc.prepare_get_query(StageGuestFeed, 1, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match=r"concrete pg\.Table class"):
        sc.prepare_get_query(SecurityDeskLog, 1, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="aliased columns"):
        sc.prepare_get_query(Guest.alias("g").email, "a@b.org", search_path=None)
    with pytest.raises(pgd.QueryBuildError, match=r"concrete pg\.Table column"):
        sc.prepare_get_query(SpeciesType.code, "savanna", search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="not a single-column primary key or UNIQUE"):
        sc.prepare_get_query(Guest.first_name, "Jumbo", search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="not a single-column primary key or UNIQUE"):
        sc.prepare_get_query(Room.number, "101", search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="not a single-column primary key or UNIQUE"):
        sc.prepare_get_query(DoorEvent.door_event_id, 1, search_path=None)


def test_prepare_exists_query_validation_and_template_caching() -> None:
    sc = importlib.import_module("pgdorm.runtime._primitives._shortcuts")

    # Select form
    _, q_sel = sc.prepare_exists_query(
        pgd.select(Guest).where(Guest.peanut_points > 0), None, has_value=False, search_path=None
    )
    assert "EXISTS (" in q_sel.sql

    # Table + PK form (cached)
    _, q_pk1 = sc.prepare_exists_query(Guest, 1, has_value=True, search_path=None)
    _, q_pk2 = sc.prepare_exists_query(Guest, 2, has_value=True, search_path=None)
    assert q_pk1.sql == q_pk2.sql
    assert "EXISTS (" in q_pk1.sql

    # BoundCol form (both unique and non-unique columns allowed!)
    _, q_col1 = sc.prepare_exists_query(Guest.country, "PT", has_value=True, search_path=None)
    _, q_col2 = sc.prepare_exists_query(Guest.country, "KE", has_value=True, search_path=None)
    assert q_col1.sql == q_col2.sql
    assert "guest.country = $1" in q_col1.sql

    # Validation guardrails
    with pytest.raises(pgd.QueryBuildError, match="does not accept a second argument"):
        sc.prepare_exists_query(pgd.select(Guest), 1, has_value=True, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="require a lookup value"):
        sc.prepare_exists_query(Guest, None, has_value=False, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="cannot look up NULL"):
        sc.prepare_exists_query(Guest, None, has_value=True, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="cannot look up NULL"):
        sc.prepare_exists_query(Guest.country, None, has_value=True, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="aliased columns"):
        sc.prepare_exists_query(Guest.alias("g").country, "PT", has_value=True, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match=r"concrete pg\.Table column"):
        sc.prepare_exists_query(SpeciesType.code, "savanna", has_value=True, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match=r"concrete pg\.Table class"):
        sc.prepare_exists_query(SecurityDeskLog, 1, has_value=True, search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="single-column primary key"):
        sc.prepare_exists_query(DoorEvent, 1, has_value=True, search_path=None)


def test_build_insert_and_update_stmt_and_pipe_handle_scalar() -> None:
    sc = importlib.import_module("pgdorm.runtime._primitives._shortcuts")

    # F1-full insert(row, into=, tag=)
    g_create = pgd.Create(Guest, email="a@b.org", first_name="A", last_name="B")
    ins_plain = pgd.compile(sc.build_insert_stmt(g_create, tag="guests.create"))
    assert "/* op:guests.create */" in ins_plain.sql
    ins_into = pgd.compile(sc.build_insert_stmt(g_create, into=_GuestSummary, tag="guests.summary"))
    assert "RETURNING guest_id, email" in ins_into.sql
    assert "/* op:guests.summary */" in ins_into.sql

    # Keyed single-row update(target, patch, *, by=, into=, tag=)
    patch = pgd.Patch(Guest, peanut_points=10)
    upd_pk = pgd.compile(sc.build_update_stmt(7, patch, tag="guests.bump"))
    assert "WHERE guest_id = $2" in upd_pk.sql
    assert "/* op:guests.bump */" in upd_pk.sql

    upd_by = pgd.compile(
        sc.build_update_stmt("a@b.org", patch, by=Guest.email, into=_GuestSummary, tag="guests.uq")
    )
    assert "WHERE email = $2" in upd_by.sql
    assert "RETURNING guest_id, email" in upd_by.sql

    # Instance update(instance, patch) — single PK and composite PK
    g_inst = Guest(guest_id=9, email="a@b.org", first_name="A", last_name="B")
    upd_inst = pgd.compile(sc.build_update_stmt(g_inst, patch, into=_GuestSummary))
    assert "WHERE guest_id = $2" in upd_inst.sql

    sa = SecurityAlert(
        security_alert_id=4,
        wing="EAST",
        dormitory_id=1,
        message="Old",
        logged_by="ada",
        shift_code="NIGHT",
    )
    upd_comp = pgd.compile(sc.build_update_stmt(sa, pgd.Patch(SecurityAlert, message="New")))
    assert "security_alert_id" in upd_comp.sql
    assert "wing" in upd_comp.sql

    # update() guardrails
    with pytest.raises(pgd.QueryBuildError, match="key cannot be None"):
        sc.build_update_stmt(None, patch)
    with pytest.raises(pgd.QueryBuildError, match="single-column primary key"):
        sc.build_update_stmt(1, pgd.Patch(DoorEvent, granted=True))
    with pytest.raises(pgd.QueryBuildError, match="expects a Table column"):
        sc.build_update_stmt("a@b.org", patch, by="email")
    with pytest.raises(pgd.QueryBuildError, match="not a single-column primary key or UNIQUE"):
        sc.build_update_stmt("A", patch, by=Guest.first_name)
    with pytest.raises(pgd.QueryBuildError, match="does not belong to patch target"):
        sc.build_update_stmt("EU", patch, by=Region.code)
    with pytest.raises(pgd.QueryBuildError, match="does not accept by="):
        sc.build_update_stmt(g_inst, patch, by=Guest.email)
    with pytest.raises(pgd.QueryBuildError, match="instead of update\\(patch, key\\)"):
        sc.build_update_stmt(patch, 7)
    with pytest.raises(pgd.QueryBuildError, match="expects a Patch"):
        sc.build_update_stmt(g_inst, 123)
    with pytest.raises(pgd.QueryBuildError, match="table mismatch"):
        sc.build_update_stmt(Region(region_id=1, code="EU", name="Europe"), patch)
    with pytest.raises(pgd.QueryBuildError, match="has no primary key"):
        sc.build_update_stmt(
            StageGuestFeed(
                email="a@b.org",
                first_name="A",
                last_name="B",
                species_type_id=Species.SAVANNA,
                country="PT",
            ),
            pgd.Patch(StageGuestFeed, country="KE"),
        )
    unsaved = Guest(email="a@b.org", first_name="A", last_name="B")
    with pytest.raises(pgd.QueryBuildError, match="unset primary key"):
        sc.build_update_stmt(unsaved, patch)
    with pytest.raises(pgd.QueryBuildError, match="expects a Patch"):
        sc.build_update_stmt("bad", "not-a-patch")

    # delete() builder: instance (single & composite PK), Table+PK, unique Col+val, into=, tag=
    del_inst = pgd.compile(sc.build_delete_stmt(g_inst, None, has_value=False, tag="guests.del"))
    assert del_inst.sql == "DELETE FROM desk.guest\nWHERE guest_id = $1\n/* op:guests.del */"
    del_pk = pgd.compile(sc.build_delete_stmt(Guest, 7, has_value=True))
    assert del_pk.sql == "DELETE FROM desk.guest\nWHERE guest_id = $1"
    del_uq = pgd.compile(
        sc.build_delete_stmt(Guest.email, "a@b.org", has_value=True, into=_GuestSummary, tag="g.uq")
    )
    assert "RETURNING guest_id, email" in del_uq.sql
    assert "/* op:g.uq */" in del_uq.sql
    del_ret_tbl = pgd.compile(sc.build_delete_stmt(g_inst, None, has_value=False, into=Guest))
    assert "RETURNING " in del_ret_tbl.sql
    del_comp = pgd.compile(sc.build_delete_stmt(sa, None, has_value=False))
    assert "security_alert_id" in del_comp.sql
    assert "wing" in del_comp.sql

    # delete() guardrails
    with pytest.raises(pgd.QueryBuildError, match="does not accept a second positional argument"):
        sc.build_delete_stmt(g_inst, 7, has_value=True)
    with pytest.raises(pgd.QueryBuildError, match="requires a non-None value"):
        sc.build_delete_stmt(Guest.email, None, has_value=True)
    with pytest.raises(pgd.QueryBuildError, match="requires a non-None value"):
        sc.build_delete_stmt(Guest.email, None, has_value=False)
    with pytest.raises(pgd.QueryBuildError, match="not a single-column primary key or UNIQUE"):
        sc.build_delete_stmt(Guest.first_name, "A", has_value=True)
    with pytest.raises(pgd.QueryBuildError, match="requires a non-None key"):
        sc.build_delete_stmt(Guest, None, has_value=True)
    with pytest.raises(pgd.QueryBuildError, match="requires a non-None key"):
        sc.build_delete_stmt(Guest, None, has_value=False)
    with pytest.raises(pgd.QueryBuildError, match="single-column primary key"):
        sc.build_delete_stmt(DoorEvent, 1, has_value=True)
    with pytest.raises(pgd.QueryBuildError, match="unset primary key"):
        sc.build_delete_stmt(unsaved, None, has_value=False)
    with pytest.raises(pgd.QueryBuildError, match="expects a Table instance"):
        sc.build_delete_stmt("not-a-table", 1, has_value=True)

    # PipeHandle scalar / scalar_or_none (both tuple-unwrapped and pre-unwrapped)
    h_tup: PipeHandle[tuple[int]] = PipeHandle()
    h_tup._resolve([(42,)], 1)
    assert h_tup.scalar() == 42
    assert h_tup.scalar_or_none() == 42
    assert h_tup.scalars() == [42]

    h_many: PipeHandle[tuple[int]] = PipeHandle()
    h_many._resolve([(1,), (2,), (3,)], 3)
    assert h_many.scalars() == [1, 2, 3]

    h_empty: PipeHandle[tuple[int]] = PipeHandle()
    h_empty._resolve([], 0)
    assert h_empty.scalar_or_none() is None
    assert h_empty.scalars() == []
    with pytest.raises(pgd.NoResultError):
        h_empty.scalar()

    h_unflushed: PipeHandle[tuple[int]] = PipeHandle()
    with pytest.raises(RuntimeError, match="not flushed"):
        h_unflushed.scalars()

    h_wide: PipeHandle[tuple[int, str]] = PipeHandle()
    h_wide._resolve([(1, "a")], 1)
    with pytest.raises(pgd.QueryBuildError, match="tuple of length 2"):
        h_wide.scalar()
    with pytest.raises(pgd.QueryBuildError, match="tuple of length 2"):
        h_wide.scalar_or_none()
    with pytest.raises(pgd.QueryBuildError, match="tuple of length 2"):
        h_wide.scalars()

    h_bool: PipeHandle[bool] = PipeHandle(unwrap_scalar=True)
    h_bool._resolve([(True,), (False,)], 2)
    assert h_bool.scalars() == [True, False]
    h_bool_one: PipeHandle[bool] = PipeHandle(unwrap_scalar=True)
    h_bool_one._resolve([(True,)], 1)
    assert h_bool_one.scalar() is True
    assert h_bool_one.scalar_or_none() is True

    h_non_tuple: PipeHandle[int] = PipeHandle(unwrap_scalar=True)
    with pytest.raises(pgd.QueryBuildError, match="got int"):
        h_non_tuple._resolve([123], 1)

    h_entity: PipeHandle[Guest] = PipeHandle()
    h_entity._resolve([g_inst], 1)
    with pytest.raises(pgd.QueryBuildError, match="got Guest"):
        h_entity.scalars()

    # Verify root exports, pgdorm.typing enum parity, and pipeline guardrails.
    for name in (
        "AliasedExpr",
        "AsofDirection",
        "BoundCol",
        "IndexMethod",
        "NamedExpr",
        "PolicyCmd",
        "ReadPipeline",
        "Setting",
        "TemporalUnique",
        "UniqueNulls",
        "Volatility",
    ):
        assert hasattr(pgt, name)
    assert set(pgd.enums.__all__) <= set(pgt.__all__)
    assert "PartitionBounds" in pgd.__all__
    for removed in (
        "DefaultPrivilegeObject",
        "PgInfinity",
        "PolicyCmd",
        "Privilege",
        "int4",
        "text_array",
    ):
        assert removed not in pgd.__all__
    assert not hasattr(pgt.ReadPipeline, "scalar_or_none")
    assert not hasattr(pgt.Pipeline, "scalar_or_none")

    pool_pipe = pgt.Pipeline(object())  # ty: ignore[invalid-argument-type]
    with pytest.raises(RuntimeError, match=r"advisory_xact_lock\(\) requires a transaction"):
        pool_pipe.advisory_xact_lock("lock-key")
    pool_pipe.notify("ch_unit", "hello")
    assert len(pool_pipe._entries) == 1
    _ = (DoorEvent, datetime(2026, 1, 1, tzinfo=UTC), Decimal("1.00"), Species.SAVANNA)


async def test_active_traces_contextvar_isolation_and_read_tx_lifecycle() -> None:
    trace_mod = importlib.import_module("pgdorm.runtime._primitives._trace")
    tx_mod = importlib.import_module("pgdorm.runtime._exec._tx")
    active_traces = trace_mod._ACTIVE_TRACES

    assert active_traces.get() == ()

    async def _task(idx: int) -> tuple[int, int]:
        rec_outer = trace_mod.TraceRecorder()
        tok_outer = active_traces.set((*active_traces.get(), rec_outer))
        try:
            await asyncio.sleep(0)
            outer_len = len(active_traces.get())
            rec_inner = trace_mod.TraceRecorder()
            tok_inner = active_traces.set((*active_traces.get(), rec_inner))
            try:
                await asyncio.sleep(0)
                inner_stack = active_traces.get()
                assert inner_stack == (rec_outer, rec_inner)
                inner_len = len(inner_stack)
            finally:
                active_traces.reset(tok_inner)
            assert active_traces.get() == (rec_outer,)
            return outer_len, inner_len
        finally:
            active_traces.reset(tok_outer)

    results = await asyncio.gather(*(_task(i) for i in range(12)))
    assert results == [(1, 2)] * 12
    assert active_traces.get() == ()

    # ReadTransaction owns _committed and _ensure_open() and passes owner_tx to _PipelineContext
    rtx = tx_mod.ReadTransaction(object())  # ty: ignore[invalid-argument-type]
    assert rtx._committed is False
    rtx._ensure_open()
    ctx = rtx.pipeline(commit=True)
    assert isinstance(ctx, tx_mod._PipelineContext)
    assert ctx._owner_tx is rtx
    assert ctx._commit is True
    rtx._committed = True
    with pytest.raises(RuntimeError, match="already committed"):
        rtx._ensure_open()
    with pytest.raises(RuntimeError, match="already committed"):
        async with rtx.pipeline():
            pass  # pragma: no cover


def test_auto_xmin_optimistic_lock_shortcuts_and_pipe_handle() -> None:
    sc = importlib.import_module("pgdorm.runtime._primitives._shortcuts")

    unsaved = FrontDeskNote(front_desk_note_id=1, dormitory_id=1, message="draft")
    note_patch = pgd.Patch(FrontDeskNote, message="edited")
    with pytest.raises(pgd.OptimisticLockError, match=r"update\(\).*without a hydrated xmin"):
        sc.build_update_stmt(unsaved, note_patch)
    with pytest.raises(pgd.OptimisticLockError, match=r"delete\(\).*without a hydrated xmin"):
        sc.build_delete_stmt(unsaved, None, has_value=False)

    hydrated = FrontDeskNote(front_desk_note_id=1, dormitory_id=1, message="draft")
    object.__setattr__(hydrated, "_pg_xmin", 42)
    upd_sql = pgd.compile(sc.build_update_stmt(hydrated, note_patch)).sql
    assert "front_desk_note_id = $2 AND xmin = $3" in upd_sql
    del_sql = pgd.compile(sc.build_delete_stmt(hydrated, None, has_value=False)).sql
    assert "front_desk_note_id = $1 AND xmin = $2" in del_sql

    # PK-keyed update/delete remain unversioned escape hatches
    pk_upd_sql = pgd.compile(sc.build_update_stmt(1, note_patch)).sql
    assert "WHERE front_desk_note_id = $2\nRETURNING" in pk_upd_sql
    assert "xmin =" not in pk_upd_sql
    pk_del_sql = pgd.compile(sc.build_delete_stmt(FrontDeskNote, 1, has_value=True)).sql
    assert "xmin" not in pk_del_sql

    assert sc.optimistic_lock_conflict_msg(hydrated, action="updating") == (
        "Concurrent modification (optimistic lock conflict) updating FrontDeskNote at version 42"
    )
    assert sc.optimistic_lock_conflict_msg(1, action="updating") is None
    assert (
        sc.optimistic_lock_conflict_msg(Region(region_id=1, code="EU", name="E"), action="updating")
        is None
    )

    # PipeHandle raises OptimisticLockError on 0-row resolution when locked, succeeds on >=1 row
    h_ok: PipeHandle[FrontDeskNote] = PipeHandle(optimistic_lock_msg="conflict")
    h_ok._resolve([hydrated], 1)
    assert h_ok.one() == hydrated
    h_del_ok: PipeHandle[object] = PipeHandle(optimistic_lock_msg="conflict")
    h_del_ok._resolve([], 1)
    assert h_del_ok.rows_affected == 1
    h_conflict: PipeHandle[FrontDeskNote] = PipeHandle(optimistic_lock_msg="conflict updating")
    with pytest.raises(pgd.OptimisticLockError, match="conflict updating"):
        h_conflict._resolve([], 0)

    # Pipeline.update / Pipeline.delete attach optimistic_lock_msg for locked instances
    pipe = pgt.Pipeline(object())  # ty: ignore[invalid-argument-type]
    h_pu = pipe.update(hydrated, note_patch)
    h_pd = pipe.delete(hydrated)
    assert h_pu._optimistic_lock_msg is not None
    assert h_pd._optimistic_lock_msg is not None
    h_unv = pipe.update(1, note_patch)
    assert h_unv._optimistic_lock_msg is None

    # Unified bulk insert shortcut helpers and Pipeline.insert(rows)
    assert sc.is_insert_row_sequence([]) is True
    assert sc.is_insert_row_sequence("abc") is False
    assert sc.is_insert_row_sequence({"a": 1}) is False

    r1 = Region(code="BULK1", name="Bulk One")
    r2 = pgd.Create(Region, code="BULK2", name="Bulk Two")
    q_bulk_tbl = pgd.compile(sc.build_insert_many_stmt([r1], tag="reg.bulk"))
    assert "unnest(" in q_bulk_tbl.sql
    assert "/* op:reg.bulk */" in q_bulk_tbl.sql
    q_bulk_dto = pgd.compile(sc.build_insert_many_stmt([r2]))
    assert "unnest(" in q_bulk_dto.sql
    with pytest.raises(pgd.QueryBuildError, match="expects a Table instance or Create DTO"):
        sc.build_insert_many_stmt(["bad"])

    pipe2 = pgt.Pipeline(object())  # ty: ignore[invalid-argument-type]
    h_empty = pipe2.insert([])
    assert h_empty.all() == []
    assert h_empty.rows_affected == 0
    assert len(pipe2._entries) == 0
    h_bulk = pipe2.insert([r1], tag="pipe.bulk")
    assert h_bulk is not None
    assert len(pipe2._entries) == 1


async def test_read_tx_and_tx_scalar_wrappers() -> None:
    """Exercise ReadTransaction and Transaction scalar/scalar_or_none/scalars directly."""

    class _StubReadTx(pgt.ReadTransaction):
        def __init__(self, rows: list[tuple[int]]) -> None:
            self._rows = rows

        async def all[T](self, stmt: pgt.ReadQuery[T]) -> list[T]:
            del stmt
            return cast(list[T], list(self._rows))

        async def one[T](self, stmt: pgt.ReadQuery[T], *, error: object = None) -> T:
            del stmt, error
            return cast(T, self._rows[0])

        async def one_or_none[T](self, stmt: pgt.ReadQuery[T]) -> T | None:
            del stmt
            return cast(T, self._rows[0]) if self._rows else None

        async def _exec_json(
            self, stmt: pgt.Executable[object], *, mode: pgt.JsonMode = pgt.JsonMode.SERVER
        ) -> bytes:
            del stmt, mode
            return b"[]"

        async def _exec_json_one(
            self, stmt: pgt.Executable[object], *, mode: pgt.JsonMode = pgt.JsonMode.SERVER
        ) -> bytes:
            del stmt, mode
            return b"{}"

        async def _exec_json_one_or_none(
            self, stmt: pgt.Executable[object], *, mode: pgt.JsonMode = pgt.JsonMode.SERVER
        ) -> bytes | None:
            del stmt, mode
            return b"{}" if self._rows else None

        def _exec_stream[T](
            self, stmt: pgt.Executable[T], *, batch_size: int = 1000
        ) -> AsyncIterator[list[T]]:
            del stmt, batch_size

            async def _gen() -> AsyncGenerator[list[T]]:
                yield cast(list[T], list(self._rows))

            return _gen()

    class _StubTx(pgt.Transaction):
        def __init__(self, rows: list[tuple[int]]) -> None:
            self._rows = rows

        async def all[T](self, stmt: pgt.Executable[T]) -> list[T]:
            del stmt
            return cast(list[T], list(self._rows))

        async def one[T](self, stmt: pgt.Executable[T], *, error: object = None) -> T:
            del stmt, error
            return cast(T, self._rows[0])

        async def one_or_none[T](self, stmt: pgt.Executable[T]) -> T | None:
            del stmt
            return cast(T, self._rows[0]) if self._rows else None

    q_id = pgd.select(Guest).columns(Guest.guest_id)
    e_cnt = pgd.count()

    rtx_hit = _StubReadTx([(42,)])
    rtx_empty = _StubReadTx([])
    assert await rtx_hit.scalar(q_id) == 42
    assert await rtx_hit.scalar(e_cnt) == 42
    assert await rtx_hit.scalar_or_none(q_id) == 42
    assert await rtx_hit.scalar_or_none(e_cnt) == 42
    assert await rtx_empty.scalar_or_none(q_id) is None
    assert await rtx_empty.scalar_or_none(e_cnt) is None
    assert await rtx_hit.scalars(q_id) == [42]
    assert await rtx_hit.scalars(e_cnt) == [42]
    assert await rtx_empty.scalars(q_id) == []
    assert await rtx_hit.json(q_id) == b"[]"
    assert await rtx_hit.json_one(q_id) == b"{}"
    assert await rtx_hit.json_one_or_none(q_id) == b"{}"
    assert await rtx_empty.json_one_or_none(q_id) is None
    assert [batch async for batch in rtx_hit.stream(q_id, batch_size=5)] == [[(42,)]]

    tx_hit = _StubTx([(7,)])
    tx_empty = _StubTx([])
    assert await tx_hit.scalar(q_id) == 7
    assert await tx_hit.scalar(e_cnt) == 7
    assert await tx_hit.scalar_or_none(q_id) == 7
    assert await tx_hit.scalar_or_none(e_cnt) == 7
    assert await tx_empty.scalar_or_none(q_id) is None
    assert await tx_empty.scalar_or_none(e_cnt) is None
    assert await tx_hit.scalars(q_id) == [7]
    assert await tx_hit.scalars(e_cnt) == [7]
    assert await tx_empty.scalars(q_id) == []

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

    tbl1, _, q1 = sc.prepare_get_query(Guest, 1, search_path=None)
    tbl2, _, q2 = sc.prepare_get_query(Guest, 2, search_path=None)
    assert (tbl1, tbl2, q1.sql) == (Guest, Guest, q2.sql)
    assert "WHERE guest_id = $1" in q1.sql

    tbl_pk, _, q_pk = sc.prepare_get_query(Guest.guest_id, 5, search_path=None)
    assert tbl_pk is Guest
    assert "WHERE guest_id = $1" in q_pk.sql
    tbl_uq, _, q_uq1 = sc.prepare_get_query(Guest.email, "a@b.org", search_path=None)
    _, _, q_uq2 = sc.prepare_get_query(Guest.email, "c@d.org", search_path=None)
    assert (tbl_uq, q_uq1.sql) == (Guest, q_uq2.sql)
    assert "WHERE email = $1" in q_uq1.sql

    for target, val, match in (
        (Guest, None, "cannot look up NULL"),
        (Guest.email, None, "cannot look up NULL"),
        (DoorEvent, 1, "single-column primary key"),
        (StageGuestFeed, 1, "single-column primary key"),
        (SecurityDeskLog, 1, r"concrete pg\.Table class"),
        (Guest.alias("g").email, "a@b.org", "aliased columns"),
        (SpeciesType.code, "savanna", r"concrete pg\.Table column"),
        (Guest.first_name, "Jumbo", "not a single-column primary key or UNIQUE"),
        (Room.number, "101", "not a single-column primary key or UNIQUE"),
        (DoorEvent.door_event_id, 1, "not a single-column primary key or UNIQUE"),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match=match):
            sc.prepare_get_query(target, val, search_path=None)


def test_prepare_exists_query_validation_and_template_caching() -> None:
    sc = importlib.import_module("pgdorm.runtime._primitives._shortcuts")

    _, q_sel = sc.prepare_exists_query(
        pgd.select(Guest).where(Guest.peanut_points > 0), None, has_value=False, search_path=None
    )
    assert "EXISTS (" in q_sel.sql
    _, q_pk1 = sc.prepare_exists_query(Guest, 1, has_value=True, search_path=None)
    _, q_pk2 = sc.prepare_exists_query(Guest, 2, has_value=True, search_path=None)
    assert q_pk1.sql == q_pk2.sql
    assert "EXISTS (" in q_pk1.sql
    _, q_col1 = sc.prepare_exists_query(Guest.country, "PT", has_value=True, search_path=None)
    _, q_col2 = sc.prepare_exists_query(Guest.country, "KE", has_value=True, search_path=None)
    assert q_col1.sql == q_col2.sql
    assert "guest.country = $1" in q_col1.sql

    for target, val, has_val, match in (
        (pgd.select(Guest), 1, True, "does not accept a second argument"),
        (Guest, None, False, "require a lookup value"),
        (Guest, None, True, "cannot look up NULL"),
        (Guest.country, None, True, "cannot look up NULL"),
        (Guest.alias("g").country, "PT", True, "aliased columns"),
        (SpeciesType.code, "savanna", True, r"concrete pg\.Table column"),
        (SecurityDeskLog, 1, True, r"concrete pg\.Table class"),
        (DoorEvent, 1, True, "single-column primary key"),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match=match):
            sc.prepare_exists_query(target, val, has_value=has_val, search_path=None)


def test_build_insert_and_update_stmt_and_pipe_handle_scalar() -> None:
    sc = importlib.import_module("pgdorm.runtime._primitives._shortcuts")

    g_create = pgd.Create(Guest, email="a@b.org", first_name="A", last_name="B")
    ins_plain = pgd.compile(sc.build_insert_stmt(g_create, tag="guests.create"))
    assert "/* op:guests.create */" in ins_plain.sql
    ins_into = pgd.compile(sc.build_insert_stmt(g_create, into=_GuestSummary, tag="guests.summary"))
    assert "RETURNING guest_id, email" in ins_into.sql
    assert "/* op:guests.summary */" in ins_into.sql

    patch = pgd.Patch(Guest, peanut_points=10)
    upd_pk = pgd.compile(sc.build_update_plan(7, patch, tag="guests.bump").stmt)
    assert "WHERE guest_id = $2" in upd_pk.sql
    assert "/* op:guests.bump */" in upd_pk.sql
    upd_by = pgd.compile(
        sc.build_update_plan(
            "a@b.org", patch, by=Guest.email, into=_GuestSummary, tag="guests.uq"
        ).stmt
    )
    assert "WHERE email = $2" in upd_by.sql
    assert "RETURNING guest_id, email" in upd_by.sql

    g_inst = Guest(guest_id=9, email="a@b.org", first_name="A", last_name="B")
    assert (
        "WHERE guest_id = $2"
        in pgd.compile(sc.build_update_plan(g_inst, patch, into=_GuestSummary).stmt).sql
    )

    sa = SecurityAlert(
        security_alert_id=4,
        wing="EAST",
        dormitory_id=1,
        message="Old",
        logged_by="ada",
        shift_code="NIGHT",
    )
    upd_comp = pgd.compile(sc.build_update_plan(sa, pgd.Patch(SecurityAlert, message="New")).stmt)
    assert "security_alert_id" in upd_comp.sql
    assert "wing" in upd_comp.sql

    unsaved = Guest(email="a@b.org", first_name="A", last_name="B")
    stage_row = StageGuestFeed(
        email="a@b.org",
        first_name="A",
        last_name="B",
        species_type_id=Species.SAVANNA,
        country="PT",
    )
    for target, p, by_col, match in (
        (None, patch, None, "key cannot be None"),
        (1, pgd.Patch(DoorEvent, granted=True), None, "single-column primary key"),
        ("a@b.org", patch, "email", "expects a Table column"),
        ("A", patch, Guest.first_name, "not a single-column primary key or UNIQUE"),
        ("EU", patch, Region.code, "does not belong to patch target"),
        (g_inst, patch, Guest.email, "does not accept by="),
        (patch, 7, None, r"instead of update\(patch, key\)"),
        (g_inst, 123, None, "expects a Patch"),
        (Region(region_id=1, code="EU", name="Europe"), patch, None, "table mismatch"),
        (stage_row, pgd.Patch(StageGuestFeed, country="KE"), None, "has no primary key"),
        (unsaved, patch, None, "unset primary key"),
        ("bad", "not-a-patch", None, "expects a Patch"),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match=match):
            sc.build_update_plan(target, p, by=by_col)

    del_inst = pgd.compile(
        sc.build_delete_plan(g_inst, None, has_value=False, tag="guests.del").stmt
    )
    assert del_inst.sql == "DELETE FROM desk.guest\nWHERE guest_id = $1\n/* op:guests.del */"
    assert (
        pgd.compile(sc.build_delete_plan(Guest, 7, has_value=True).stmt).sql
        == "DELETE FROM desk.guest\nWHERE guest_id = $1"
    )
    del_uq = pgd.compile(
        sc.build_delete_plan(
            Guest.email, "a@b.org", has_value=True, into=_GuestSummary, tag="g.uq"
        ).stmt
    )
    assert "RETURNING guest_id, email" in del_uq.sql
    assert "/* op:g.uq */" in del_uq.sql
    assert (
        "RETURNING "
        in pgd.compile(sc.build_delete_plan(g_inst, None, has_value=False, into=Guest).stmt).sql
    )
    del_comp = pgd.compile(sc.build_delete_plan(sa, None, has_value=False).stmt)
    assert "security_alert_id" in del_comp.sql
    assert "wing" in del_comp.sql

    for target, val, has_val, match in (
        (g_inst, 7, True, "does not accept a second positional argument"),
        (Guest.email, None, True, "requires a non-None value"),
        (Guest.email, None, False, "requires a non-None value"),
        (Guest.first_name, "A", True, "not a single-column primary key or UNIQUE"),
        (Guest, None, True, "requires a non-None key"),
        (Guest, None, False, "requires a non-None key"),
        (DoorEvent, 1, True, "single-column primary key"),
        (unsaved, None, False, "unset primary key"),
        ("not-a-table", 1, True, "expects a Table instance"),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match=match):
            sc.build_delete_plan(target, val, has_value=has_val)

    h_tup: PipeHandle[tuple[int]] = PipeHandle()
    h_tup._resolve([(42,)], 1)
    assert (h_tup.scalar(), h_tup.scalar_or_none(), h_tup.scalars()) == (42, 42, [42])
    h_many: PipeHandle[tuple[int]] = PipeHandle()
    h_many._resolve([(1,), (2,), (3,)], 3)
    assert h_many.scalars() == [1, 2, 3]
    h_empty: PipeHandle[tuple[int]] = PipeHandle()
    h_empty._resolve([], 0)
    assert (h_empty.scalar_or_none(), h_empty.scalars()) == (None, [])
    with pytest.raises(pgd.errors.NoResultError):
        h_empty.scalar()
    with pytest.raises(RuntimeError, match="not flushed"):
        PipeHandle().scalars()

    h_wide: PipeHandle[tuple[int, str]] = PipeHandle()
    h_wide._resolve([(1, "a")], 1)
    for fn in (h_wide.scalar, h_wide.scalar_or_none, h_wide.scalars):
        with pytest.raises(pgd.errors.QueryBuildError, match="tuple of length 2"):
            fn()

    h_bool: PipeHandle[bool] = PipeHandle(unwrap_scalar=True)
    h_bool._resolve([(True,), (False,)], 2)
    assert h_bool.scalars() == [True, False]
    h_bool_one: PipeHandle[bool] = PipeHandle(unwrap_scalar=True)
    h_bool_one._resolve([(True,)], 1)
    assert h_bool_one.scalar() is True
    assert h_bool_one.scalar_or_none() is True
    with pytest.raises(pgd.errors.QueryBuildError, match="got int"):
        PipeHandle(unwrap_scalar=True)._resolve([123], 1)
    h_entity: PipeHandle[Guest] = PipeHandle()
    h_entity._resolve([g_inst], 1)
    with pytest.raises(pgd.errors.QueryBuildError, match="got Guest"):
        h_entity.scalars()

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
    pool_pipe.notify(pgd.Channel("ch_unit"), "hello")
    assert len(pool_pipe._entries) == 1
    _ = (datetime(2026, 1, 1, tzinfo=UTC), Decimal("1.00"))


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
                assert active_traces.get() == (rec_outer, rec_inner)
                inner_len = len(active_traces.get())
            finally:
                active_traces.reset(tok_inner)
            assert active_traces.get() == (rec_outer,)
            return outer_len, inner_len
        finally:
            active_traces.reset(tok_outer)

    assert await asyncio.gather(*(_task(i) for i in range(12))) == [(1, 2)] * 12
    assert active_traces.get() == ()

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
    with pytest.raises(
        pgd.errors.OptimisticLockError, match=r"update\(\).*without a hydrated xmin"
    ):
        sc.build_update_plan(unsaved, note_patch)
    with pytest.raises(
        pgd.errors.OptimisticLockError, match=r"delete\(\).*without a hydrated xmin"
    ):
        sc.build_delete_plan(unsaved, None, has_value=False)

    hydrated = FrontDeskNote(front_desk_note_id=1, dormitory_id=1, message="draft")
    object.__setattr__(hydrated, "_pg_xmin", 42)
    assert (
        "front_desk_note_id = $2 AND xmin = $3"
        in pgd.compile(sc.build_update_plan(hydrated, note_patch).stmt).sql
    )
    assert (
        "front_desk_note_id = $1 AND xmin = $2"
        in pgd.compile(sc.build_delete_plan(hydrated, None, has_value=False).stmt).sql
    )
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires version="):
        sc.build_update_plan(1, note_patch)
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires version="):
        sc.build_delete_plan(FrontDeskNote, 1, has_value=True)
    with pytest.raises(pgd.errors.QueryBuildError, match=r"do not pass version="):
        sc.build_update_plan(hydrated, note_patch, version=42)
    with pytest.raises(pgd.errors.QueryBuildError, match=r"do not pass version="):
        sc.build_delete_plan(hydrated, None, has_value=False, version=42)
    with pytest.raises(pgd.errors.SchemaLintError, match="optimistic_lock=True"):
        sc.build_update_plan(1, pgd.Patch(Region, name="X"), version=7)
    with pytest.raises(pgd.errors.SchemaLintError, match="optimistic_lock=True"):
        sc.build_delete_plan(Region, 1, has_value=True, version=7)
    with pytest.raises(ValueError, match="non-negative integer"):
        sc.build_update_plan(1, note_patch, version=-1)
    with pytest.raises(ValueError, match="non-negative integer"):
        sc.build_update_plan(1, note_patch, version=True)

    pk_optout_sql = pgd.compile(sc.build_update_plan(1, note_patch, version=None).stmt).sql
    assert "WHERE front_desk_note_id = $2\nRETURNING" in pk_optout_sql
    assert "xmin =" not in pk_optout_sql
    assert (
        "xmin"
        not in pgd.compile(
            sc.build_delete_plan(FrontDeskNote, 1, has_value=True, version=None).stmt
        ).sql
    )
    pk_ver_plan = sc.build_update_plan(1, note_patch, version=42)
    assert "front_desk_note_id = $2 AND xmin = $3" in pgd.compile(pk_ver_plan.stmt).sql
    assert pk_ver_plan.conflict_msg == (
        "Concurrent modification (optimistic lock conflict) updating FrontDeskNote at version 42"
    )
    assert pk_ver_plan.key_exists_stmt is not None
    del_ver_plan = sc.build_delete_plan(FrontDeskNote, 1, has_value=True, version=42)
    assert "front_desk_note_id = $1 AND xmin = $2" in pgd.compile(del_ver_plan.stmt).sql
    assert del_ver_plan.key_exists_stmt is not None
    assert sc.build_update_plan(1, pgd.Patch(Region, name="X"), version=None).conflict_msg is None

    h_ok: PipeHandle[FrontDeskNote] = PipeHandle(optimistic_lock_msg="conflict")
    h_ok._resolve([hydrated], 1)
    assert h_ok.one() == hydrated
    h_del_ok: PipeHandle[object] = PipeHandle(optimistic_lock_msg="conflict")
    h_del_ok._resolve([], 1)
    assert h_del_ok.rows_affected == 1
    with pytest.raises(pgd.errors.OptimisticLockError, match="conflict updating"):
        PipeHandle(optimistic_lock_msg="conflict updating")._resolve([], 0)

    pipe = pgt.Pipeline(object())  # ty: ignore[invalid-argument-type]
    assert pipe.update(hydrated, note_patch)._optimistic_lock_msg is not None
    assert pipe.delete(hydrated)._optimistic_lock_msg is not None
    assert pipe.update(1, note_patch, version=None)._optimistic_lock_msg is None
    assert pipe.update(1, note_patch, version=42)._optimistic_lock_msg is None
    assert len(pipe._entries) == 5  # hydrated upd/del + optout upd + versioned upd + conflict probe

    assert (
        sc.is_insert_row_sequence([]),
        sc.is_insert_row_sequence("abc"),
        sc.is_insert_row_sequence({"a": 1}),
    ) == (True, False, False)
    r1 = Region(code="BULK1", name="Bulk One")
    q_bulk_tbl = pgd.compile(sc.build_insert_many_stmt([r1], tag="reg.bulk"))
    assert "unnest(" in q_bulk_tbl.sql
    assert "/* op:reg.bulk */" in q_bulk_tbl.sql
    assert (
        "unnest("
        in pgd.compile(
            sc.build_insert_many_stmt([pgd.Create(Region, code="BULK2", name="Bulk Two")])
        ).sql
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="expects a Table instance or Create DTO"):
        sc.build_insert_many_stmt(["bad"])  # ty: ignore[invalid-argument-type]

    pipe2 = pgt.Pipeline(object())  # ty: ignore[invalid-argument-type]
    h_empty = pipe2.insert([])
    assert (h_empty.all(), h_empty.rows_affected, len(pipe2._entries)) == ([], 0, 0)
    assert pipe2.insert([r1], tag="pipe.bulk") is not None
    assert len(pipe2._entries) == 1


async def test_read_tx_and_tx_scalar_wrappers() -> None:
    """Exercise ReadTransaction and Transaction scalar/scalar_or_none/scalars directly."""

    class _StubReadTx(pgt.ReadTransaction):
        def __init__(self, rows: list[tuple[int]]) -> None:
            self._rows = rows

        async def _exec_all[T](self, stmt: pgt.Executable[T]) -> list[T]:
            del stmt
            return cast(list[T], list(self._rows))

        async def _exec_one[T](self, stmt: pgt.Executable[T], *, error: object = None) -> T:
            del stmt, error
            return cast(T, self._rows[0])

        async def _exec_one_or_none[T](self, stmt: pgt.Executable[T]) -> T | None:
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

        async def _exec_all[T](self, stmt: pgt.Executable[T]) -> list[T]:
            del stmt
            return cast(list[T], list(self._rows))

        async def _exec_one[T](self, stmt: pgt.Executable[T], *, error: object = None) -> T:
            del stmt, error
            return cast(T, self._rows[0])

        async def _exec_one_or_none[T](self, stmt: pgt.Executable[T]) -> T | None:
            del stmt
            return cast(T, self._rows[0]) if self._rows else None

    q_id, e_cnt = pgd.select(Guest).columns(Guest.guest_id), pgd.fn.count()
    rtx_hit, rtx_empty = _StubReadTx([(42,)]), _StubReadTx([])
    for expr in (q_id, e_cnt):
        assert await rtx_hit.scalar(expr) == 42
        assert await rtx_hit.scalar_or_none(expr) == 42
        assert await rtx_empty.scalar_or_none(expr) is None
        assert await rtx_hit.scalars(expr) == [42]
    assert await rtx_empty.scalars(q_id) == []
    assert (
        await rtx_hit.json(q_id),
        await rtx_hit.json_one(q_id),
        await rtx_hit.json_one_or_none(q_id),
    ) == (b"[]", b"{}", b"{}")
    assert await rtx_empty.json_one_or_none(q_id) is None
    assert [batch async for batch in rtx_hit.stream(q_id, batch_size=5)] == [[(42,)]]

    tx_hit, tx_empty = _StubTx([(7,)]), _StubTx([])
    for expr in (q_id, e_cnt):
        assert await tx_hit.scalar(expr) == 7
        assert await tx_hit.scalar_or_none(expr) == 7
        assert await tx_empty.scalar_or_none(expr) is None
        assert await tx_hit.scalars(expr) == [7]
    assert await tx_empty.scalars(q_id) == []

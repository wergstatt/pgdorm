"""Unit tests for OnCommitError, role settings, DML rollback, and partition verification."""

import importlib
import pickle
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import cast
from uuid import UUID

import pytest

import pgdorm as pgd
from tests.test_support.dorm import DoorEvent, Guest, Room, Species

prepare_tx_settings = importlib.import_module(
    "pgdorm.runtime._exec._tx_settings"
).prepare_tx_settings
_is_multi_row_capable_dml = importlib.import_module(
    "pgdorm.runtime._exec._write_executor"
)._is_multi_row_capable_dml
_pv_mod = importlib.import_module("pgdorm.runtime._primitives._partition_verify")
partition_bounds_match = _pv_mod.partition_bounds_match
verify_partition_rows = _pv_mod.verify_partition_rows

pytestmark = pytest.mark.unit


def test_on_commit_error_preserves_subclass_on_split_and_except_star() -> None:
    err1 = ValueError("hook 1 failed")
    err2 = KeyError("hook 2 failed")
    grp = pgd.errors.OnCommitError("on_commit failed", [err1, err2])
    assert isinstance(grp, pgd.errors.PgdormError)
    assert isinstance(grp, ExceptionGroup)

    matched, rest = grp.split(ValueError)
    assert isinstance(matched, pgd.errors.OnCommitError)
    assert isinstance(rest, pgd.errors.OnCommitError)
    assert len(matched.exceptions) == 1
    assert len(rest.exceptions) == 1

    caught_val: list[Exception] = []
    caught_key: list[Exception] = []
    try:
        raise grp
    except* ValueError as eg_v:
        caught_val.extend(eg_v.exceptions)
    except* KeyError as eg_k:
        caught_key.extend(eg_k.exceptions)
    assert caught_val == [err1]
    assert caught_key == [err2]


def test_prepare_tx_settings_enforces_role_required_settings() -> None:
    tenant = pgd.setting("app.tenant_id", int)
    actor = pgd.setting("app.actor", str)
    role = pgd.Role("app_user").require_settings(tenant, actor)

    with pytest.raises(ValueError, match="requires local_settings"):
        prepare_tx_settings(None, role=role)
    with pytest.raises(ValueError, match=r"app\.actor"):
        prepare_tx_settings({tenant: 42}, role=role)

    norm = prepare_tx_settings({tenant: 42, actor: "maya"}, role=role)
    assert norm is not None
    pairs = norm.items()
    assert ("role", "app_user") in pairs
    assert ("app.tenant_id", "42") in pairs
    assert ("app.actor", "maya") in pairs


def test_multi_row_capable_dml_classification() -> None:
    g = Guest(email="a@savanna.org", first_name="A", last_name="B")
    single_insert = pgd.insert(Guest).values(g)
    single_insert_ret = single_insert.returning(Guest)
    bulk_insert = pgd.insert_many(Guest, [g]).returning(Guest)
    upd_pk = pgd.update(Guest).set(first_name="C").where(Guest.guest_id == 1).returning(Guest)
    del_pk = pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest)
    upd = pgd.update(Guest).set(first_name="C").where(Guest.first_name == "A").returning(Guest)
    dele = pgd.delete(Guest).where(Guest.first_name == "A").returning(Guest)
    ins_sel = (
        pgd.insert(Room)
        .from_select(
            pgd.select(Room).columns(
                Room.dormitory_id,
                Room.number,
                Room.floor,
                Room.room_category_type_id,
                Room.max_guests,
            ),
            columns=(
                Room.dormitory_id,
                Room.number,
                Room.floor,
                Room.room_category_type_id,
                Room.max_guests,
            ),
        )
        .returning(Room)
    )
    mrg = (
        pgd.merge(Guest)
        .using_rows([g])
        .on(Guest.email)
        .when_not_matched_insert(
            email=Guest.email, first_name=Guest.first_name, last_name=Guest.last_name
        )
        .returning(Guest)
    )
    prep_upd = pgd.prepare(
        pgd.update(Guest)
        .set(first_name="C")
        .where(Guest.first_name == pgd.param("fn", str))
        .returning(Guest)
    ).bind(fn="A")
    prep_pk_upd = pgd.prepare(
        pgd.update(Guest)
        .set(first_name="C")
        .where(Guest.guest_id == pgd.param("gid", int))
        .returning(Guest)
    ).bind(gid=1)
    prep_sel = pgd.prepare(pgd.select(Guest).where(Guest.guest_id == pgd.param("gid", int))).bind(
        gid=1
    )

    assert _is_multi_row_capable_dml(single_insert) is False
    assert _is_multi_row_capable_dml(single_insert_ret) is False
    assert _is_multi_row_capable_dml(upd_pk) is False
    assert _is_multi_row_capable_dml(del_pk) is False
    assert _is_multi_row_capable_dml(prep_pk_upd) is False
    assert _is_multi_row_capable_dml(pgd.prepare(upd_pk)) is False
    assert _is_multi_row_capable_dml(pgd.select(Guest)) is False
    assert _is_multi_row_capable_dml(prep_sel) is False

    full_upd = (
        pgd.update(Guest)
        .set(first_name="C")
        .allow_full_table(reason="unit classification check")
        .returning(Guest)
    )
    assert _is_multi_row_capable_dml(bulk_insert) is True
    assert _is_multi_row_capable_dml(upd) is True
    assert _is_multi_row_capable_dml(full_upd) is True
    assert _is_multi_row_capable_dml(dele) is True
    assert _is_multi_row_capable_dml(ins_sel) is True
    assert _is_multi_row_capable_dml(mrg) is True
    assert _is_multi_row_capable_dml(prep_upd) is True


def test_partition_bounds_match_and_verify_partition_rows() -> None:
    # DEFAULT, HASH, RANGE (tz equivalence, MINVALUE/MAXVALUE, date, int, escaped quotes), LIST.
    assert partition_bounds_match("DEFAULT", pgd.PartitionBounds.default()) is True
    assert partition_bounds_match("FOR VALUES IN ('a')", pgd.PartitionBounds.default()) is False

    h = pgd.PartitionBounds.hash(modulus=4, remainder=1)
    assert partition_bounds_match("FOR VALUES WITH (modulus 4, remainder 1)", h) is True
    assert partition_bounds_match("FOR VALUES WITH (modulus 4, remainder 2)", h) is False
    assert partition_bounds_match("DEFAULT", h) is False

    tz_plus2 = timezone(timedelta(hours=2))
    r_tz = pgd.PartitionBounds.range(
        datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('2026-01-01 02:00:00+02') TO ('2026-02-01 02:00:00+02')",
            r_tz,
        )
        is True
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('2026-01-01 00:00:00+00') TO ('2026-03-01 00:00:00+00')",
            r_tz,
        )
        is False
    )

    r_multi = pgd.PartitionBounds.range(
        (pgd.PartitionBounds.MINVALUE, date(2026, 1, 1)),
        (pgd.PartitionBounds.MAXVALUE, date(2026, 2, 1)),
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM (MINVALUE, '2026-01-01') TO (MAXVALUE, '2026-02-01')",
            r_multi,
        )
        is True
    )
    assert partition_bounds_match("DEFAULT", r_multi) is False

    r_str = pgd.PartitionBounds.range("O'Brien", "Zebra")
    assert partition_bounds_match("FOR VALUES FROM ('O''Brien') TO ('Zebra')", r_str) is True
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('2026-01-01'::date) TO ('2026-02-01'::date)",
            pgd.PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1)),
        )
        is True
    )
    assert (
        partition_bounds_match("FOR VALUES FROM (1, 2) TO (3, 4)", pgd.PartitionBounds.range(1, 3))
        is False
    )

    uid = UUID("01900000-0000-7000-8000-000000000001")
    lst = pgd.PartitionBounds.list(
        None,
        True,
        False,
        Decimal("10.50"),
        uid,
        Species.SAVANNA,
        datetime(2026, 1, 1, 2, 0, tzinfo=tz_plus2),
    )
    assert (
        partition_bounds_match(
            f"FOR VALUES IN (1, false, true, '2026-01-01 00:00:00+00', 10.5, '{uid}', NULL)",
            lst,
        )
        is True
    )
    assert partition_bounds_match("FOR VALUES IN (1, 2)", lst) is False
    assert partition_bounds_match("FOR VALUES IN (1, 99)", pgd.PartitionBounds.list(1, 2)) is False
    assert partition_bounds_match("DEFAULT", lst) is False

    # verify_partition_rows checks parent schema/table, standalone tables, and bounds mismatch.
    specs = [("door_event_2026_01", r_tz)]
    verify_partition_rows(DoorEvent, specs, [])
    verify_partition_rows(
        DoorEvent,
        specs,
        [
            (
                "door_event_2026_01",
                "security",
                "door_event",
                "FOR VALUES FROM ('2026-01-01 00:00:00+00') TO ('2026-02-01 00:00:00+00')",
                "security",
            )
        ],
    )
    with pytest.raises(pgd.errors.SchemaLintError, match="standalone non-partition table"):
        verify_partition_rows(
            DoorEvent, specs, [("door_event_2026_01", None, None, None, "security")]
        )
    with pytest.raises(
        pgd.errors.SchemaLintError, match="does not match expected partition parent"
    ):
        verify_partition_rows(
            DoorEvent,
            specs,
            [
                (
                    "door_event_2026_01",
                    "ops",
                    "room",
                    "FOR VALUES FROM ('2026-01-01 00:00:00+00') TO ('2026-02-01 00:00:00+00')",
                    "security",
                )
            ],
        )
    with pytest.raises(pgd.errors.SchemaLintError, match="has bounds"):
        verify_partition_rows(
            DoorEvent,
            specs,
            [("door_event_2026_01", "security", "door_event", "DEFAULT", "security")],
        )

    # Typed coercion handles PG-quoted numeric/int/date/timestamp/bool/uuid/text & TZ resolution.
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('0') TO ('1000')",
            pgd.PartitionBounds.range(0, 1000),
            col_types=("bigint",),
        )
        is True
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('0') TO ('1000')",
            pgd.PartitionBounds.range(0, 1001),
            col_types=("bigint",),
        )
        is False
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('0') TO ('1000')",
            pgd.PartitionBounds.range(0, Decimal("1000.00")),
            col_types=("numeric",),
        )
        is True
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('2026-01-01 00:00:00+01') TO ('2026-02-01 00:00:00+01')",
            pgd.PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1)),
            col_types=("timestamptz",),
            session_tz="Europe/Berlin",
        )
        is True
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('2025-12-31 19:00:00-05') TO ('2026-01-31 19:00:00-05')",
            pgd.PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1)),
            col_types=("timestamptz",),
            session_tz="America/New_York",
        )
        is False
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('2026-01-01 00:00:00+00') TO ('2026-02-01 00:00:00+00')",
            pgd.PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1)),
            col_types=("timestamptz",),
            session_tz="Not/A_Real_Zone",
        )
        is True
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('2026-01-01 00:00:00') TO ('2026-02-01 00:00:00')",
            pgd.PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1)),
            col_types=("timestamp",),
        )
        is True
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('2026-01-01') TO ('2026-02-01')",
            pgd.PartitionBounds.range(
                datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
                datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
            ),
            col_types=("date",),
        )
        is True
    )
    assert (
        partition_bounds_match(
            "FOR VALUES IN ('true', 'false')",
            pgd.PartitionBounds.list(True, False),
            col_types=("boolean",),
        )
        is True
    )
    assert (
        partition_bounds_match(
            f"FOR VALUES IN ('{uid}')",
            pgd.PartitionBounds.list(uid),
            col_types=("uuid",),
        )
        is True
    )
    assert (
        partition_bounds_match(
            "FOR VALUES IN ('NORTH', 'SOUTH')",
            pgd.PartitionBounds.list("NORTH", "SOUTH"),
            col_types=("text",),
        )
        is True
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM (MINVALUE) TO (MAXVALUE)",
            pgd.PartitionBounds.range(pgd.PartitionBounds.MINVALUE, pgd.PartitionBounds.MAXVALUE),
            col_types=("bigint",),
        )
        is True
    )
    assert (
        partition_bounds_match(
            "FOR VALUES FROM ('infinity') TO ('infinity')",
            pgd.PartitionBounds.range("infinity", "infinity"),
            col_types=("date",),
        )
        is True
    )
    # Plain non-Table object triggers meta=None fallback in verify_partition_rows.
    verify_partition_rows(object, [], [])


def test_postgres_and_wire_exceptions_pickle_roundtrip() -> None:
    for exc_cls in (
        pgd.errors.PostgresError,
        pgd.errors.UniqueViolationError,
        pgd.errors.InFailedSqlTransactionError,
        pgd.errors.RetryablePgError,
    ):
        exc = exc_cls("boom")
        restored = pickle.loads(pickle.dumps(exc))  # noqa: S301
        assert type(restored) is exc_cls
        assert str(restored) == "boom"

    for runtime_exc in (
        pgd.errors.OutcomeUnknownError("commit lost"),
        pgd.errors.WireTimeoutError("deadline exceeded"),
    ):
        restored_rt = pickle.loads(pickle.dumps(runtime_exc))  # noqa: S301
        assert type(restored_rt) is type(runtime_exc)
        assert str(restored_rt) == str(runtime_exc)

    for lookup_exc in (
        pgd.errors.NoResultError(
            "Expected exactly 1 row from 'room' [tag=get_room], got 0",
            tag="get_room",
            table="room",
            shape_hash=12345,
        ),
        pgd.errors.MultipleResultsError(
            "Expected exactly 1 row from 'guest' [tag=by_email], got 2",
            tag="by_email",
            table="guest",
            shape_hash=67890,
        ),
    ):
        restored_lu = pickle.loads(pickle.dumps(lookup_exc))  # noqa: S301
        assert type(restored_lu) is type(lookup_exc)
        assert str(restored_lu) == str(lookup_exc)
        assert restored_lu.tag == lookup_exc.tag
        assert restored_lu.table == lookup_exc.table
        assert restored_lu.shape_hash == lookup_exc.shape_hash

    assert cast(object, pgd.errors.OnCommitError) is not None


def test_lookup_error_context_extraction_and_custom_error_hook() -> None:
    import importlib

    helpers = importlib.import_module("pgdorm.runtime._exec._exec_helpers")
    from tests.test_support.dorm import Guest

    class _CustomNotFoundError(Exception):
        pass

    stmt = pgd.select(Guest).where(Guest.email == "secret@savanna.org").tag("lookup_guest")
    ctx = helpers.extract_query_error_context(stmt, shape_hash=999)
    assert ctx.table == "guest"
    assert ctx.tag == "lookup_guest"
    assert ctx.shape_hash == 999

    # Default NoResultError carries table/tag/shape_hash and NEVER leaks parameter values
    with pytest.raises(pgd.errors.NoResultError) as exc_info:
        helpers.pick_one([], ctx=ctx)
    assert "from 'guest'" in str(exc_info.value)
    assert "[tag=lookup_guest]" in str(exc_info.value)
    assert "secret@savanna.org" not in str(exc_info.value)
    assert exc_info.value.table == "guest"
    assert exc_info.value.tag == "lookup_guest"
    assert exc_info.value.shape_hash == 999

    # Custom exception class receives contextual message
    with pytest.raises(_CustomNotFoundError, match=r"from 'guest' \[tag=lookup_guest\], got 0"):
        helpers.pick_one([], ctx=ctx, error=_CustomNotFoundError)

    # Custom 0-arg factory is invoked on 0 rows
    with pytest.raises(KeyError, match="custom-404"):
        helpers.pick_one([], ctx=ctx, error=lambda: KeyError("custom-404"))

    # >1 rows ALWAYS raises MultipleResultsError even when error= is supplied
    with pytest.raises(pgd.errors.MultipleResultsError, match="got 2") as multi_info:
        helpers.pick_one([1, 2], ctx=ctx, error=_CustomNotFoundError)
    assert multi_info.value.table == "guest"
    assert multi_info.value.tag == "lookup_guest"

    # Invalid error= arguments fail loudly with TypeError
    with pytest.raises(TypeError, match="factory must return a BaseException"):
        helpers.pick_one([], ctx=ctx, error=lambda: "not-an-exc")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="expects an exception class or callable"):
        helpers.pick_one([], ctx=ctx, error=123)  # ty: ignore[invalid-argument-type]

    # Unwraps Returning, WithQuery, and DML _table + translates json lookup errors cleanly
    del_ret = pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest).tag("del_g")
    del_ctx = helpers.extract_query_error_context(del_ret, shape_hash=7)
    assert del_ctx.table == "guest"
    assert del_ctx.tag == "del_g"

    c = pgd.cte("c", pgd.select(Guest).columns(Guest.guest_id))
    wq = pgd.with_(c, query=pgd.select(Guest).where(Guest.guest_id == 1)).tag("with_g")
    w_ctx = helpers.extract_query_error_context(wq, shape_hash=8)
    assert w_ctx.table == "guest"
    assert w_ctx.tag == "with_g"

    scalar_ctx = helpers.extract_query_error_context(pgd.select_expr(pgd.lit(1)))
    assert scalar_ctx.table is None
    assert scalar_ctx.tag is None

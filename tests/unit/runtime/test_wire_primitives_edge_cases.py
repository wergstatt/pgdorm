"""Unit tests covering edge cases across pure-Python runtime primitive modules."""

import importlib
import json
import pickle
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from types import SimpleNamespace
from typing import Any, NamedTuple, cast

import pytest
from pydantic import BaseModel, ValidationError
from pydantic_core import PydanticSerializationError

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.enums import IsolationLevel, OnDelete
from tests.test_support.dorm import (
    Booking,
    DoorEvent,
    DoorEventDefault,
    FrontDeskNote,
    Guest,
    Region,
    Room,
    SecurityDeskLog,
    SpeciesType,
)

pytestmark = pytest.mark.unit


class _GuestNamedTuple(NamedTuple):
    guest_id: int
    email: str


class _GuestModelLike(BaseModel):
    guest_id: int
    email: str


class _OpaqueTarget:
    pass


class _PydanticPayload(BaseModel):
    body: str


class _NonIntEnum(Enum):
    HERD = "herd"


@dataclass(frozen=True, kw_only=True, slots=True)
class _NestedMeta:
    label: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _EnumPayload:
    species: _NonIntEnum
    meta: _NestedMeta | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class _BadJsonPayload:
    marker: object


def test_options_deferrable_requires_not_read_only_false() -> None:
    opts = importlib.import_module("pgdorm.runtime._primitives._options")
    with pytest.raises(ValueError, match="deferrable=True requires"):
        opts.TxOptions(isolation=IsolationLevel.SERIALIZABLE, read_only=False, deferrable=True)
    valid = opts.TxOptions(
        isolation=IsolationLevel.SERIALIZABLE,
        read_only=True,
        deferrable=True,
        statement_timeout=timedelta(seconds=2),
    )
    assert valid.deferrable is True


@pytest.mark.parametrize(
    ("error_arg", "exc_cls", "match"),
    [
        (KeyError, KeyError, "Expected exactly 1 row"),
        (lambda: "not-an-exception", TypeError, "factory must return a BaseException"),
        (123, TypeError, "expects an exception class or callable"),
    ],
)
def test_pipe_handle_missing_error_variants(
    error_arg: object, exc_cls: type[Exception], match: str
) -> None:
    handle = importlib.import_module("pgdorm.runtime._primitives._pipe_handle").PipeHandle(
        table="guest", tag="lookup"
    )
    handle._resolve([], 0)
    with pytest.raises(exc_cls, match=match):
        handle.one(error=error_arg)  # ty: ignore[invalid-argument-type]


async def test_trace_properties_snapshot_and_unentered_aexit() -> None:
    tr = importlib.import_module("pgdorm.runtime._primitives._trace")
    opts = importlib.import_module("pgdorm.runtime._primitives._options")
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")
    trace = tr.Trace()
    await trace.__aexit__(None, None, None)
    async with trace:
        ev = opts.WireFlushInfo(
            statements=(
                wt.ExecutedStmtInfo(sql="SELECT 1", op_tag="ping", shape_hash=0, prepared_hit=True),
            ),
            sync_count=1,
            wall_us=5,
        )
        tr.emit_trace_flush(999, ev)
    assert trace.sqls == ("SELECT 1",)
    assert trace.all_prepared_cache_hits is True
    snap = trace.to_snapshot_dict()
    assert snap["rtts"] == 1
    assert snap["statement_count"] == 1
    assert snap["statements"] == [{"sql": "SELECT 1", "op_tag": "ping", "prepared_hit": True}]


def test_errors_display_matches_pickle_and_class_23_fallback() -> None:
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")
    assert str(errs.PostgresError("boom", op_tag="q1", stmt_index=2)) == "boom [op:q1] (stmt #2)"
    fields = wt.PgErrorFields(
        sqlstate="23505",
        message="dup key",
        severity="ERROR",
        detail="Key exists",
        hint="Use upsert",
        position=12,
        schema_name="public",
        table_name="guest",
        column_name="email",
        data_type_name="text",
        constraint_name="uq_email",
        routine="_bt_check_unique",
    )
    uq_err = errs.pg_error_from_fields(fields, sql="INSERT ...", op_tag="ins", stmt_index=0)
    assert uq_err.matches(
        sqlstate="23505", constraint="uq_email", table="guest", column="email", schema="public"
    )
    assert not uq_err.matches(sqlstate="23503")
    restored = pickle.loads(pickle.dumps(uq_err))  # noqa: S301
    assert type(restored) is errs.UniqueViolationError
    assert (
        restored.sqlstate,
        restored.constraint_name,
        restored.sql,
        restored.op_tag,
        restored.stmt_index,
    ) == ("23505", "uq_email", "INSERT ...", "ins", 0)
    assert (
        type(errs.pg_error_from_fields(wt.PgErrorFields(sqlstate="23999", message="custom")))
        is errs.IntegrityError
    )


def test_error_match_column_and_unique_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")
    assert errs._owner_matches(SimpleNamespace(), None) is True
    assert errs._resolve_col_names([Guest.email, "raw_name", 123]) == (Guest, ("email", "raw_name"))

    extra_uq = SimpleNamespace(columns=("number",), name="uq_room_num_custom")
    monkeypatch.setattr(Room, "__pg_resolved_uniques__", (*Room.__pg_resolved_uniques__, extra_uq))
    uq_err = errs.UniqueViolationError(
        "dup",
        fields=wt.PgErrorFields(
            sqlstate="23505",
            schema_name=Room.__pg_schema__,
            table_name=Room.__pg_table__,
            constraint_name="uq_room_num_custom",
        ),
    )
    no_cname = errs.UniqueViolationError("dup", fields=wt.PgErrorFields(sqlstate="23505"))
    assert uq_err.matches(Room.number)
    assert not no_cname.matches(pgd.Unique(Guest.email))
    assert not uq_err.matches(pgd.Unique(Guest.email))
    assert uq_err.matches(pgd.Unique(Room.number, name="uq_room_num_custom"))
    assert not uq_err.matches(pgd.Unique(Room.number, name="other_name"))


def test_error_match_check_temporal_exclude_and_fk_branches() -> None:
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")

    no_cname = errs.CheckViolationError("ck", fields=wt.PgErrorFields(sqlstate="23514"))
    named_ck = pgd.Check(Guest.peanut_points >= 0, name="ck_pp_nonneg")
    assert not no_cname.matches(named_ck)
    ck_no_tbl = errs.CheckViolationError(
        "ck", fields=wt.PgErrorFields(sqlstate="23514", constraint_name="ck_pp_nonneg")
    )
    assert ck_no_tbl.matches(named_ck)
    assert not ck_no_tbl.matches(pgd.Check(Guest.peanut_points >= 0))
    assert not no_cname.matches(pgd.TemporalUnique(Room.dormitory_id, Room.number))
    assert errs._match_temporal_unique(ck_no_tbl, SimpleNamespace(col_refs=(), name=None)) is False  # ty: ignore[invalid-argument-type]

    ex_err = errs.ExclusionViolationError(
        "ex",
        fields=wt.PgErrorFields(
            sqlstate="23P01",
            schema_name=Room.__pg_schema__,
            table_name=Room.__pg_table__,
            constraint_name="ex_room_custom",
        ),
    )
    assert (
        errs._match_exclude_obj(
            ex_err,
            cast(
                Any,
                SimpleNamespace(
                    elements=[("lower(code)", "="), (Room.number, "=")],
                    using="gist",
                    name="ex_room_custom",
                ),
            ),
        )
        is True
    )
    assert (
        errs._match_exclude_obj(
            ex_err,
            cast(Any, SimpleNamespace(elements=[("expr_only", "=")], using="gist", name="ex")),
        )
        is False
    )

    named_fk = pgd.ForeignKey(
        [Booking.primary_guest_id],
        [Guest.guest_id],
        on_delete=OnDelete.RESTRICT,
        name="fk_booking_guest_named",
    )
    assert not errs.ForeignKeyViolationError(
        "fk", fields=wt.PgErrorFields(sqlstate="23503")
    ).matches(named_fk)
    fk_err = errs.ForeignKeyViolationError(
        "fk",
        fields=wt.PgErrorFields(
            sqlstate="23503",
            schema_name=Booking.__pg_schema__,
            table_name=Booking.__pg_table__,
            constraint_name="fk_booking_guest_named",
        ),
    )
    assert fk_err.matches(named_fk)
    assert not fk_err.matches(
        pgd.ForeignKey([Room.dormitory_id], [Guest.guest_id], on_delete=OnDelete.RESTRICT)
    )
    fk_res = errs.ForeignKeyViolationError(
        "fk",
        fields=wt.PgErrorFields(
            sqlstate="23503",
            schema_name=Booking.__pg_schema__,
            table_name=Booking.__pg_table__,
            constraint_name=Booking.__pg_resolved_fks__[1].name,
        ),
    )
    assert (
        errs._match_fk_obj(
            fk_res,
            cast(
                Any,
                SimpleNamespace(
                    local_refs=(Booking.primary_guest_id,), ref_cols=("guest_id",), name=None
                ),
            ),
        )
        is True
    )
    assert (
        fk_res.matches(
            pgd.ForeignKey([Booking.primary_guest_id], [Room.room_id], on_delete=OnDelete.RESTRICT)
        )
        is True
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://[::1", "<invalid-dsn>"),
        ("postgresql://localhost/db", "postgresql://localhost/db"),
        ("postgresql://alice@localhost/db", "postgresql://alice@localhost/db"),
        (
            "postgresql://alice@localhost/db?password=topsecret&sslmode=require",
            "postgresql://alice@localhost/db?password=***&sslmode=require",
        ),
        (
            "host=localhost port=5432 user=alice password=mysecret dbname=app",
            "host=localhost port=5432 user=alice password=*** dbname=app",
        ),
        (
            "host=localhost password='my \\'quoted\\' secret' dbname=app",
            "host=localhost password=*** dbname=app",
        ),
        ("host=localhost user=alice dbname=app", "host=localhost user=alice dbname=app"),
    ],
)
def test_dsn_redaction_cases(raw: str, expected: str) -> None:
    assert (
        importlib.import_module("pgdorm.runtime._primitives._wire_types").redact_dsn(raw)
        == expected
    )


def test_dsn_redaction_and_conninfo_validation() -> None:
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")
    dc = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")
    assert "***" in wt.redact_dsn("postgresql://alice:secret@localhost/db")
    ci, cb = dc.build_connect_conninfo(
        "postgresql://u:p@localhost:5432/db?channel_binding=require",
        password="rot",
        application_name="app",
        extra_options="-c statement_timeout=1000",
    )
    assert cb == "require"
    assert "rot" in ci
    assert "statement_timeout=1000" in ci
    with pytest.raises(errs.WireTransportError):
        dc.build_connect_conninfo("mysql://localhost/db")


def test_partition_verify_edge_cases() -> None:
    pv = importlib.import_module("pgdorm.runtime._primitives._partition_verify")
    buf: list[str] = []
    assert pv._consume_quoted_csv("'unterminated", 0, buf) == len("'unterminated")
    assert pv._split_top_level_csv("f(1, 2), 3, ") == ["f(1, 2)", "3"]
    kind, val = pv._normalize_string_atom("2025-05-01 10:20:30")
    assert (kind, str(val)) == ("dt_naive", "2025-05-01 10:20:30")
    assert pv._parse_bound_atom("1.2.3") == ("raw", "1.2.3")
    assert pv._parse_range_parts("BAD") is None
    assert pv._parse_range_parts("FROM (1) NO_TO") is None
    assert (
        pv.partition_bounds_match(
            "FOR VALUES BAD", pgd.PartitionBounds(kind="range", values_sql="FROM (1) TO (10)")
        )
        is False
    )
    assert (
        pv.partition_bounds_match(
            "FOR VALUES BAD", pgd.PartitionBounds(kind="list", values_sql="IN (1, 2)")
        )
        is False
    )
    assert (
        pv.partition_bounds_match(
            "FOR VALUES IN (1)", pgd.PartitionBounds(kind="list", values_sql="NOT_IN")
        )
        is False
    )
    assert pv._parse_hash_kv("BAD") is None
    assert pv._parse_hash_kv("WITH (modulus 4, junk, remainder nope)") == {"modulus": 4}
    pv.verify_partition_rows(
        DoorEvent,
        [("door_event_default", pgd.PartitionBounds(kind="default"))],
        [
            (
                "unrelated_part",
                DoorEvent.__pg_schema__,
                DoorEvent.__pg_table__,
                "DEFAULT",
                "public",
            ),
            (
                "door_event_default",
                DoorEvent.__pg_schema__,
                DoorEvent.__pg_table__,
                "DEFAULT",
                "public",
            ),
        ],
    )


def test_explain_plan_except_tables_properties_and_policy() -> None:
    ex = importlib.import_module("pgdorm.runtime._primitives._explain")
    opts = importlib.import_module("pgdorm.runtime._primitives._options")

    raw = json.dumps(
        [
            {
                "Plan": {
                    "Node Type": "Seq Scan",
                    "Relation Name": Guest.__pg_table__,
                    "Startup Cost": 0.0,
                    "Total Cost": 12.5,
                    "Plan Rows": 42,
                    "Temp Read Blocks": 0,
                    "Temp Written Blocks": 0,
                },
                "Planning Time": 0.5,
                "Execution Time": 1.2,
            }
        ]
    )
    plan = ex.ExplainPlan("SELECT * FROM guest", raw)
    assert plan.has_seq_scan is True
    assert plan.plan_rows == 42.0
    assert ex._except_table_names(cast(Any, [Guest, "manual_table", 123])) == {
        Guest.__pg_table__,
        "manual_table",
    }
    assert (
        ex.parse_explain_plan(
            "SELECT * FROM guest",
            raw,
            policy=opts.ExplainPolicy(
                forbid_seq_scan=True, except_tables=(Guest,), max_total_cost=100.0
            ),
        ).total_cost
        == 12.5
    )
    with pytest.raises(AssertionError, match="ExplainPolicy violated"):
        ex.parse_explain_plan(
            "SELECT * FROM guest", raw, policy=opts.ExplainPolicy(forbid_seq_scan=True)
        )
    with pytest.raises(ValueError, match="non-empty JSON array"):
        ex.ExplainPlan("SELECT 1", "{}")
    with pytest.raises(ValueError, match="missing top-level 'Plan'"):
        ex.ExplainPlan("SELECT 1", "[{}]")

    rich = ex.ExplainPlan(
        "SELECT ...",
        json.dumps(
            [
                {
                    "Plan": {
                        "Node Type": "Sort",
                        "Operation": "Update",
                        "Join Type": "Left",
                        "Scan Direction": "Backward",
                        "Sort Key": ["id", 123],
                        "Total Cost": 50.0,
                        "Actual Rows": 5,
                        "Shared Hit Blocks": 10,
                        "Shared Read Blocks": 2,
                        "Temp Read Blocks": 1,
                        "Temp Written Blocks": 3,
                        "Plans": [
                            "non-dict-ignored",
                            {
                                "Node Type": "Index Only Scan",
                                "Parent Relationship": "Outer",
                                "Index Name": "idx_guest_email",
                                "Relation Name": Guest.__pg_table__,
                                "Index Cond": "(email = 'a')",
                                "Filter": "(guest_id > 0)",
                                "Total Cost": 10.0,
                            },
                            {
                                "Node Type": "Seq Scan",
                                "Relation Name": Room.__pg_table__,
                                "Total Cost": 5.0,
                            },
                        ],
                    },
                    "Planning": {
                        "Shared Hit Blocks": 4,
                        "Shared Read Blocks": 1,
                        "Temp Read Blocks": 0,
                        "Temp Written Blocks": 0,
                    },
                }
            ]
        ),
    )
    assert rich.node_types == ["Sort", "Index Only Scan", "Seq Scan"]
    assert (
        rich.actual_rows,
        rich.shared_hit_blocks,
        rich.shared_read_blocks,
        rich.temp_read_blocks,
        rich.temp_written_blocks,
    ) == (5.0, 10, 2, 1, 3)
    assert "Index Only Scan using idx_guest_email" in rich.summary()
    assert f"Seq Scan on {Room.__pg_table__}" in rich.summary()
    st = rich.format_structure()
    assert all(
        tok in st
        for tok in (
            "[Backward]",
            "sort_key: id",
            "index_cond: (email = 'a')",
            "filter: (guest_id > 0)",
        )
    )
    rich.assert_no_seq_scan(except_tables=(Room,))
    rich.assert_uses_index("idx_guest_email")
    rich.assert_index_only_scan("idx_guest_email")
    for fn, exc_cls, pat in (
        (rich.assert_no_seq_scan, AssertionError, "Unexpected Seq Scan"),
        (lambda: rich.assert_uses_index("idx_missing"), AssertionError, "Expected index"),
        (
            lambda: rich.assert_index_only_scan("idx_missing"),
            AssertionError,
            "Expected Index Only Scan",
        ),
        (rich.assert_no_temp_spill, AssertionError, "Unexpected temp disk spill"),
        (
            lambda: rich.policy_violations(cast(Any, "not-a-policy")),
            TypeError,
            "expects an ExplainPolicy",
        ),
    ):
        with pytest.raises(exc_cls, match=pat):
            fn()
    assert (
        len(
            rich.policy_violations(
                opts.ExplainPolicy(
                    forbid_seq_scan=True, max_total_cost=10.0, forbid_temp_spill=True
                )
            )
        )
        == 3
    )
    assert (
        rich.policy_violations(opts.ExplainPolicy(forbid_seq_scan=False, forbid_temp_spill=False))
        == ()
    )
    no_buf = ex.ExplainPlan("SELECT 1", json.dumps([{"Plan": {"Node Type": "Result"}}]))
    assert no_buf.shared_hit_blocks is None
    with pytest.raises(ValueError, match="requires buffer counters"):
        no_buf.assert_no_temp_spill()
    plan.assert_no_temp_spill()
    assert ex.parse_explain_plan("SELECT 1", raw) is not None


def test_listen_codec_and_channel_edge_cases() -> None:
    ls = importlib.import_module("pgdorm.runtime._primitives._listen")
    encoded = ls.encode_notify_payload(
        _EnumPayload(species=_NonIntEnum.HERD, meta=_NestedMeta(label="herd"))
    )
    assert '"herd"' in encoded
    with pytest.raises(PydanticSerializationError):
        ls.encode_notify_payload(_BadJsonPayload(marker=object()))
    dec = ls.build_payload_decoder(_EnumPayload)
    assert dec(encoded) == _EnumPayload(species=_NonIntEnum.HERD, meta=_NestedMeta(label="herd"))
    with pytest.raises(ValidationError):
        dec('{"species": "invalid"}')
    ch = ls.Channel("events", _PydanticPayload)
    assert ch.payload_type is _PydanticPayload
    assert isinstance(hash(ch), int)
    assert ch.encode_payload(_PydanticPayload(body="hi")) == '{"body":"hi"}'
    with pytest.raises(TypeError, match="expects _PydanticPayload payload"):
        ch.encode_payload("wrong")


def test_shortcuts_validation_returning_and_versioned_ops(monkeypatch: pytest.MonkeyPatch) -> None:
    sc = importlib.import_module("pgdorm.runtime._primitives._shortcuts")
    with pytest.raises(pgd.errors.QueryBuildError, match=r"concrete pg\.Table class"):
        sc.prepare_get_query(SpeciesType, "savanna", search_path=None)
    with pytest.raises(pgd.errors.QueryBuildError, match="cannot mutate read_only table"):
        sc.build_delete_stmt(DoorEventDefault, 1, has_value=True)
    monkeypatch.setattr(
        Room,
        "__pg_resolved_uniques__",
        (*Room.__pg_resolved_uniques__, SimpleNamespace(columns=("number",), where=None)),
    )
    r_tbl, r_stmt, r_comp = sc.prepare_get_query(Room.number, "101", search_path=None)
    assert r_tbl is Room
    assert "number" in r_comp.sql
    assert isinstance(r_stmt, pgt.ReadBoundQuery)
    monkeypatch.setattr(SecurityDeskLog, "__pg_table__", "")
    with pytest.raises(pgd.errors.QueryBuildError, match=r"concrete pg\.Table column"):
        sc.prepare_get_query(SecurityDeskLog.shift_code, "A", search_path=None)

    assert sc.build_insert_stmt(Region(region_id=1, code="EU", name="Europe")) is not None
    with pytest.raises(pgd.errors.QueryBuildError, match="expects a Table instance or Create DTO"):
        sc.build_insert_stmt(123)
    g_create = pgd.Create(Guest, email="dumbo@dorm.org", first_name="Dumbo", last_name="Pachyderm")
    assert sc.build_insert_stmt(g_create, into=_GuestNamedTuple) is not None
    assert sc.build_insert_stmt(g_create, into=_GuestModelLike) is not None
    with pytest.raises(TypeError, match=r"into\(\) requires"):
        sc.build_insert_stmt(g_create, into=_OpaqueTarget)

    guest = Guest(guest_id=1, email="dumbo@dorm.org", first_name="Dumbo", last_name="Pachyderm")
    note = FrontDeskNote(front_desk_note_id=1, dormitory_id=1, room_id=None, message="hello")
    patch = pgd.Patch(FrontDeskNote, message="updated")
    for fn, exc_cls, pat in (
        (
            lambda: sc.build_versioned_update_stmt(guest, pgd.Patch(Guest, peanut_points=20)),
            pgd.errors.SchemaLintError,
            "optimistic_lock=True",
        ),
        (
            lambda: sc.build_versioned_update_stmt(note, patch),
            pgd.errors.OptimisticLockError,
            "without a hydrated xmin",
        ),
        (
            lambda: sc.build_versioned_delete_stmt(guest),
            pgd.errors.SchemaLintError,
            "optimistic_lock=True",
        ),
        (
            lambda: sc.build_versioned_delete_stmt(note),
            pgd.errors.OptimisticLockError,
            "without a hydrated xmin",
        ),
    ):
        with pytest.raises(exc_cls, match=pat):
            fn()
    object.__setattr__(note, "_pg_xmin", 77)
    assert sc.build_versioned_update_stmt(note, patch, tag="upd_note")[1] == 77
    assert sc.build_versioned_delete_stmt(note, tag="del_note")[1] == 77
    assert sc.build_versioned_delete_stmt(note)[1] == 77

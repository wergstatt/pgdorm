"""Unit tests covering edge cases across pure-Python runtime primitive modules."""

import asyncio
import importlib
import json
import pickle
from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum
from types import SimpleNamespace
from typing import Annotated, NamedTuple
from uuid import UUID

import pytest
from pydantic import BaseModel

import pgdorm as pgd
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


class _FakePydanticPayload:
    def __init__(self, body: str) -> None:
        self.body = body

    def model_dump_json(self) -> str:
        return json.dumps({"body": self.body})

    @classmethod
    def model_validate_json(cls, raw: str) -> _FakePydanticPayload:
        data = json.loads(raw)
        return cls(body=str(data["body"]))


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


@dataclass(frozen=True, kw_only=True, slots=True)
class _CoercePayload:
    uid: Annotated[UUID, "id"]
    tags: list[int]
    either: UUID | date
    count: int
    nullable: str | None = None
    optional_note: str = "default-note"


def test_options_deferrable_requires_not_read_only_false() -> None:
    opts = importlib.import_module("pgdorm.runtime._primitives._options")
    with pytest.raises(ValueError, match="deferrable=True requires"):
        opts.TxOptions(
            isolation=IsolationLevel.SERIALIZABLE,
            read_only=False,
            deferrable=True,
        )
    valid = opts.TxOptions(
        isolation=IsolationLevel.SERIALIZABLE,
        read_only=True,
        deferrable=True,
        statement_timeout=timedelta(seconds=2),
    )
    assert valid.deferrable is True


def test_pipe_handle_missing_error_variants() -> None:
    ph = importlib.import_module("pgdorm.runtime._primitives._pipe_handle")
    handle = ph.PipeHandle(table="guest", tag="lookup")
    handle._resolve([], 0)

    with pytest.raises(KeyError, match="Expected exactly 1 row"):
        handle.one(error=KeyError)

    with pytest.raises(TypeError, match="factory must return a BaseException"):
        handle.one(error=lambda: "not-an-exception")  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match="expects an exception class or callable"):
        handle.one(error=123)  # ty: ignore[invalid-argument-type]


def test_wire_types_parse_error_fields_edge_cases() -> None:
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")

    no_nul_end = wt.parse_error_fields(b"Mhello\x00")
    assert no_nul_end.message == "hello"

    truncated = wt.parse_error_fields(b"Mtruncated")
    assert truncated.message == ""

    bad_pos = wt.parse_error_fields(b"Pnotanint\x00Mmsg\x00\x00")
    assert bad_pos.position is None
    assert bad_pos.message == "msg"


def test_trace_properties_snapshot_and_unentered_aexit() -> None:
    tr = importlib.import_module("pgdorm.runtime._primitives._trace")
    opts = importlib.import_module("pgdorm.runtime._primitives._options")
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")

    trace = tr.Trace()

    async def _run() -> None:
        await trace.__aexit__(None, None, None)
        async with trace:
            ev = opts.WireFlushInfo(
                statements=(
                    wt.ExecutedStmtInfo(
                        sql="SELECT 1",
                        op_tag="ping",
                        shape_hash=0,
                        prepared_hit=True,
                    ),
                ),
                sync_count=1,
                bytes_sent=10,
                bytes_recv=20,
                wall_us=5,
            )
            tr.emit_trace_flush(999, ev)

    asyncio.run(_run())
    assert trace.sqls == ("SELECT 1",)
    assert trace.all_prepared_cache_hits is True
    snap = trace.to_snapshot_dict()
    assert snap["rtts"] == 1
    assert snap["statement_count"] == 1
    assert snap["statements"] == [{"sql": "SELECT 1", "op_tag": "ping", "prepared_hit": True}]


def test_errors_display_matches_pickle_and_class_23_fallback() -> None:
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")

    no_sqlstate = errs.PostgresError("boom", op_tag="q1", stmt_index=2)
    assert str(no_sqlstate) == "boom [op:q1] (stmt #2)"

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
        sqlstate="23505",
        constraint="uq_email",
        table="guest",
        column="email",
        schema="public",
    )
    assert not uq_err.matches(sqlstate="23503")

    restored = pickle.loads(pickle.dumps(uq_err))  # noqa: S301
    assert type(restored) is errs.UniqueViolationError
    assert restored.sqlstate == "23505"
    assert restored.constraint_name == "uq_email"
    assert restored.sql == "INSERT ..."
    assert restored.op_tag == "ins"
    assert restored.stmt_index == 0

    custom_23 = errs.pg_error_from_fields(
        wt.PgErrorFields(sqlstate="23999", message="custom integrity")
    )
    assert type(custom_23) is errs.IntegrityError


def test_error_match_column_and_unique_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    em = importlib.import_module("pgdorm.runtime._primitives._error_match")
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")

    assert em._owner_matches(SimpleNamespace(), None) is True
    owner, names = em._resolve_col_names([Guest.email, "raw_name", 123])
    assert owner is Guest
    assert names == ("email", "raw_name")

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
    assert uq_err.matches(Room.number)

    no_cname = errs.UniqueViolationError("dup", fields=wt.PgErrorFields(sqlstate="23505"))
    assert not no_cname.matches(pgd.Unique(Guest.email))
    assert not uq_err.matches(pgd.Unique(Guest.email))
    assert uq_err.matches(pgd.Unique(Room.number, name="uq_room_num_custom"))
    assert not uq_err.matches(pgd.Unique(Room.number, name="other_name"))


def test_error_match_check_temporal_exclude_and_fk_branches() -> None:
    em = importlib.import_module("pgdorm.runtime._primitives._error_match")
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")

    no_cname = errs.CheckViolationError("ck", fields=wt.PgErrorFields(sqlstate="23514"))
    named_ck = pgd.Check(Guest.peanut_points >= 0, name="ck_pp_nonneg")
    unnamed_ck = pgd.Check(Guest.peanut_points >= 0)
    assert not no_cname.matches(named_ck)

    ck_no_tbl = errs.CheckViolationError(
        "ck",
        fields=wt.PgErrorFields(sqlstate="23514", constraint_name="ck_pp_nonneg"),
    )
    assert ck_no_tbl.matches(named_ck)
    assert not ck_no_tbl.matches(unnamed_ck)

    tuq = pgd.TemporalUnique(Room.dormitory_id, Room.number)
    assert not no_cname.matches(tuq)
    empty_tuq = SimpleNamespace(col_refs=(), name=None)
    assert em._match_temporal_unique(ck_no_tbl, empty_tuq) is False  # ty: ignore[invalid-argument-type]

    ex_err = errs.ExclusionViolationError(
        "ex",
        fields=wt.PgErrorFields(
            sqlstate="23P01",
            schema_name=Room.__pg_schema__,
            table_name=Room.__pg_table__,
            constraint_name="ex_room_custom",
        ),
    )
    ex_mixed = SimpleNamespace(
        elements=[("lower(code)", "="), (Room.number, "=")],
        using="gist",
        name="ex_room_custom",
    )
    ex_no_owner = SimpleNamespace(elements=[("expr_only", "=")], using="gist", name="ex")
    assert em._match_exclude_obj(ex_err, ex_mixed) is True  # ty: ignore[invalid-argument-type]
    assert em._match_exclude_obj(ex_err, ex_no_owner) is False  # ty: ignore[invalid-argument-type]

    fk_no_cname = errs.ForeignKeyViolationError("fk", fields=wt.PgErrorFields(sqlstate="23503"))
    named_fk = pgd.ForeignKey(
        [Booking.primary_guest_id],
        [Guest.guest_id],
        on_delete=OnDelete.RESTRICT,
        name="fk_booking_guest_named",
    )
    assert not fk_no_cname.matches(named_fk)

    booking_fk_name = Booking.__pg_resolved_fks__[1].name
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
    wrong_owner_fk = pgd.ForeignKey(
        [Room.dormitory_id],
        [Guest.guest_id],
        on_delete=OnDelete.RESTRICT,
    )
    assert not fk_err.matches(wrong_owner_fk)

    fk_resolved_err = errs.ForeignKeyViolationError(
        "fk",
        fields=wt.PgErrorFields(
            sqlstate="23503",
            schema_name=Booking.__pg_schema__,
            table_name=Booking.__pg_table__,
            constraint_name=booking_fk_name,
        ),
    )
    fk_str_ref = SimpleNamespace(
        local_refs=(Booking.primary_guest_id,),
        ref_cols=("guest_id",),
        name=None,
    )
    assert em._match_fk_obj(fk_resolved_err, fk_str_ref) is True  # ty: ignore[invalid-argument-type]
    fk_mismatch_ref = pgd.ForeignKey(
        [Booking.primary_guest_id],
        [Room.room_id],
        on_delete=OnDelete.RESTRICT,
    )
    assert fk_resolved_err.matches(fk_mismatch_ref) is True


def test_dsn_parsing_ipv6_validation_and_redaction() -> None:
    dsn = importlib.import_module("pgdorm.runtime._primitives._dsn")

    parsed_v6 = dsn.parse_dsn("postgresql://u:p@[::1]/db")
    assert parsed_v6.hosts == (dsn.ParsedHost(host="::1", port=5432),)

    parsed_v6_port = dsn.parse_dsn("postgresql://u:p@[::1]:5433/db")
    assert parsed_v6_port.hosts == (dsn.ParsedHost(host="::1", port=5433),)

    parsed_bare = dsn.parse_dsn("postgresql://localhost/mydb")
    assert parsed_bare.user == "postgres"
    assert parsed_bare.password is None
    assert parsed_bare.hosts == (dsn.ParsedHost(host="localhost", port=5432),)

    with pytest.raises(ValueError, match="Empty host entry"):
        dsn.parse_dsn("postgresql://u:p@host1,/db")
    with pytest.raises(ValueError, match="Malformed IPv6 host"):
        dsn._parse_host_port("[::1")
    with pytest.raises(ValueError, match="Malformed IPv6 host/port"):
        dsn._parse_host_port("[::1]bad")
    with pytest.raises(ValueError, match="Invalid port"):
        dsn._parse_port("abc")
    with pytest.raises(ValueError, match="Port out of range"):
        dsn._parse_port("70000")
    with pytest.raises(ValueError, match="Missing host"):
        dsn.parse_dsn("postgresql://u:p@/db")
    with pytest.raises(ValueError, match="Invalid sslmode"):
        dsn.parse_dsn("postgresql://localhost/db?sslmode=bogus")
    with pytest.raises(ValueError, match="Invalid connect_timeout"):
        dsn.parse_dsn("postgresql://localhost/db?connect_timeout=nope")
    with pytest.raises(ValueError, match="connect_timeout must be > 0"):
        dsn.parse_dsn("postgresql://localhost/db?connect_timeout=0")
    with pytest.raises(ValueError, match="Unsupported PostgreSQL DSN scheme"):
        dsn.parse_dsn("mysql://localhost/db")

    assert dsn.redact_dsn("http://[::1") == "<invalid-dsn>"
    assert dsn.redact_dsn("postgresql://localhost/db") == "postgresql://localhost/db"
    assert dsn.redact_dsn("postgresql://alice@localhost/db") == "postgresql://alice@localhost/db"


def test_partition_verify_edge_cases() -> None:
    pv = importlib.import_module("pgdorm.runtime._primitives._partition_verify")

    buf: list[str] = []
    assert pv._consume_quoted_csv("'unterminated", 0, buf) == len("'unterminated")
    assert pv._split_top_level_csv("f(1, 2), 3, ") == ["f(1, 2)", "3"]

    kind, val = pv._normalize_string_atom("2025-05-01 10:20:30")
    assert kind == "dt_naive"
    assert str(val) == "2025-05-01 10:20:30"

    assert pv._parse_bound_atom("1.2.3") == ("raw", "1.2.3")
    assert pv._parse_range_parts("BAD") is None
    assert pv._parse_range_parts("FROM (1) NO_TO") is None

    rng = pgd.PartitionBounds(kind="range", values_sql="FROM (1) TO (10)")
    assert pv.partition_bounds_match("FOR VALUES BAD", rng) is False

    lst = pgd.PartitionBounds(kind="list", values_sql="IN (1, 2)")
    assert pv.partition_bounds_match("FOR VALUES BAD", lst) is False
    bad_lst = pgd.PartitionBounds(kind="list", values_sql="NOT_IN")
    assert pv.partition_bounds_match("FOR VALUES IN (1)", bad_lst) is False

    assert pv._parse_hash_kv("BAD") is None
    assert pv._parse_hash_kv("WITH (modulus 4, junk, remainder nope)") == {"modulus": 4}

    unknown = pgd.PartitionBounds(kind="other", values_sql="X")
    assert pv.partition_bounds_match("FOR VALUES X", unknown) is False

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

    names = ex._except_table_names([Guest, "manual_table", 123])  # ty: ignore[invalid-argument-type]
    assert names == {Guest.__pg_table__, "manual_table"}

    allow_policy = opts.ExplainPolicy(
        forbid_seq_scan=True,
        except_tables=(Guest,),
        max_total_cost=100.0,
    )
    checked = ex.parse_explain_plan("SELECT * FROM guest", raw, policy=allow_policy)
    assert checked.total_cost == 12.5

    strict_policy = opts.ExplainPolicy(forbid_seq_scan=True)
    with pytest.raises(AssertionError, match="ExplainPolicy violated"):
        ex.parse_explain_plan("SELECT * FROM guest", raw, policy=strict_policy)

    # Full node formatting, buffer sums, assertions, and invalid payload errors
    with pytest.raises(ValueError, match="non-empty JSON array"):
        ex.ExplainPlan("SELECT 1", "{}")
    with pytest.raises(ValueError, match="missing top-level 'Plan'"):
        ex.ExplainPlan("SELECT 1", "[{}]")

    rich_raw = json.dumps(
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
    )
    rich = ex.ExplainPlan("SELECT ...", rich_raw)
    assert rich.node_types == ["Sort", "Index Only Scan", "Seq Scan"]
    assert rich.actual_rows == 5.0
    assert rich.shared_hit_blocks == 10
    assert rich.shared_read_blocks == 2
    assert rich.temp_read_blocks == 1
    assert rich.temp_written_blocks == 3
    assert "Index Only Scan using idx_guest_email" in rich.summary()
    assert f"Seq Scan on {Room.__pg_table__}" in rich.summary()
    struct_txt = rich.format_structure()
    assert "[Backward]" in struct_txt
    assert "sort_key: id" in struct_txt
    assert "index_cond: (email = 'a')" in struct_txt
    assert "filter: (guest_id > 0)" in struct_txt

    rich.assert_no_seq_scan(except_tables=(Room,))
    with pytest.raises(AssertionError, match="Unexpected Seq Scan"):
        rich.assert_no_seq_scan()
    rich.assert_uses_index("idx_guest_email")
    with pytest.raises(AssertionError, match="Expected index"):
        rich.assert_uses_index("idx_missing")
    rich.assert_index_only_scan("idx_guest_email")
    with pytest.raises(AssertionError, match="Expected Index Only Scan"):
        rich.assert_index_only_scan("idx_missing")
    with pytest.raises(AssertionError, match="Unexpected temp disk spill"):
        rich.assert_no_temp_spill()

    with pytest.raises(TypeError, match="expects an ExplainPolicy"):
        rich.policy_violations("not-a-policy")  # ty: ignore[invalid-argument-type]
    violations = rich.policy_violations(
        opts.ExplainPolicy(forbid_seq_scan=True, max_total_cost=10.0, forbid_temp_spill=True)
    )
    assert len(violations) == 3
    assert (
        rich.policy_violations(opts.ExplainPolicy(forbid_seq_scan=False, forbid_temp_spill=False))
        == ()
    )

    no_buf_plan = ex.ExplainPlan("SELECT 1", json.dumps([{"Plan": {"Node Type": "Result"}}]))
    assert no_buf_plan.shared_hit_blocks is None
    with pytest.raises(ValueError, match="requires buffer counters"):
        no_buf_plan.assert_no_temp_spill()
    plan.assert_no_temp_spill()
    assert ex.parse_explain_plan("SELECT 1", raw) is not None


def test_listen_codec_and_channel_edge_cases() -> None:
    ls = importlib.import_module("pgdorm.runtime._primitives._listen")

    encoded_enum = ls.encode_notify_payload(
        _EnumPayload(species=_NonIntEnum.HERD, meta=_NestedMeta(label="herd"))
    )
    assert '"herd"' in encoded_enum

    with pytest.raises(TypeError, match="not JSON serializable"):
        ls.encode_notify_payload(_BadJsonPayload(marker=object()))

    dec = ls.build_payload_decoder(_CoercePayload)
    uid_str = "01900000-0000-7000-8000-000000000001"
    assert ls._coerce_dc_value(uid_str, Annotated[UUID, "id"]) == UUID(uid_str)
    raw = json.dumps(
        {
            "uid": uid_str,
            "tags": [1, 2],
            "either": "not-a-uuid-or-date",
            "count": "not-an-int",
            "nullable": None,
        }
    )
    decoded = dec(raw)
    assert isinstance(decoded, _CoercePayload)
    assert decoded.uid == UUID(uid_str)
    assert decoded.tags == [1, 2]
    assert decoded.either == "not-a-uuid-or-date"
    assert decoded.count == "not-an-int"
    assert decoded.nullable is None
    assert decoded.optional_note == "default-note"

    ch = ls.Channel("events", _FakePydanticPayload)
    assert ch.payload_type is _FakePydanticPayload
    assert isinstance(hash(ch), int)
    assert ch.encode_payload(_FakePydanticPayload("hi")) == '{"body": "hi"}'
    with pytest.raises(TypeError, match="expects _FakePydanticPayload payload"):
        ch.encode_payload("wrong")


def test_shortcuts_validation_returning_and_versioned_ops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sc = importlib.import_module("pgdorm.runtime._primitives._shortcuts")

    with pytest.raises(pgd.QueryBuildError, match=r"concrete pg\.Table class"):
        sc.prepare_get_query(SpeciesType, "savanna", search_path=None)
    with pytest.raises(pgd.QueryBuildError, match="cannot mutate read_only table"):
        sc.build_delete_stmt(DoorEventDefault, 1, has_value=True)

    extra_uq = SimpleNamespace(columns=("number",), where=None)
    monkeypatch.setattr(Room, "__pg_resolved_uniques__", (*Room.__pg_resolved_uniques__, extra_uq))
    tbl, col_name, _ = sc.prepare_get_query(Room.number, "101", search_path=None)
    assert tbl is Room
    assert col_name == "number"

    monkeypatch.setattr(SecurityDeskLog, "__pg_table__", "")
    with pytest.raises(pgd.QueryBuildError, match=r"concrete pg\.Table column"):
        sc.prepare_get_query(SecurityDeskLog.shift_code, "A", search_path=None)

    # _apply_returning: NamedTuple, model_fields, and opaque fallback
    reg = Region(region_id=1, code="EU", name="Europe")
    ins_tbl = sc.build_insert_stmt(reg)
    assert ins_tbl is not None
    with pytest.raises(pgd.QueryBuildError, match="expects a Table instance or Create DTO"):
        sc.build_insert_stmt(123)

    g_create = pgd.Create(
        Guest,
        email="dumbo@dorm.org",
        first_name="Dumbo",
        last_name="Pachyderm",
    )
    assert sc.build_insert_stmt(g_create, into=_GuestNamedTuple) is not None
    assert sc.build_insert_stmt(g_create, into=_GuestModelLike) is not None
    with pytest.raises(TypeError, match="into\\(\\) requires"):
        sc.build_insert_stmt(g_create, into=_OpaqueTarget)

    # Versioned update & delete
    guest_inst = Guest(
        guest_id=1,
        email="dumbo@dorm.org",
        first_name="Dumbo",
        last_name="Pachyderm",
    )
    note_no_xmin = FrontDeskNote(
        front_desk_note_id=1,
        dormitory_id=1,
        room_id=None,
        message="hello",
    )
    note_patch = pgd.Patch(FrontDeskNote, message="updated")

    with pytest.raises(pgd.SchemaLintError, match="optimistic_lock=True"):
        sc.build_versioned_update_stmt(guest_inst, pgd.Patch(Guest, peanut_points=20))
    with pytest.raises(pgd.OptimisticLockError, match="without a hydrated xmin"):
        sc.build_versioned_update_stmt(note_no_xmin, note_patch)

    with pytest.raises(pgd.SchemaLintError, match="optimistic_lock=True"):
        sc.build_versioned_delete_stmt(guest_inst)
    with pytest.raises(pgd.OptimisticLockError, match="without a hydrated xmin"):
        sc.build_versioned_delete_stmt(note_no_xmin)

    note_xmin = FrontDeskNote(
        front_desk_note_id=1,
        dormitory_id=1,
        room_id=None,
        message="hello",
    )
    object.__setattr__(note_xmin, "_pg_xmin", 77)
    upd_stmt, v1 = sc.build_versioned_update_stmt(note_xmin, note_patch, tag="upd_note")
    assert upd_stmt is not None
    assert v1 == 77
    del_stmt, v2 = sc.build_versioned_delete_stmt(note_xmin, tag="del_note")
    assert del_stmt is not None
    assert v2 == 77
    del_stmt_untagged, v3 = sc.build_versioned_delete_stmt(note_xmin)
    assert del_stmt_untagged is not None
    assert v3 == 77


def test_wire_cancel_stream_no_data_batch_reader_and_pg19_gating() -> None:
    wp = importlib.import_module("pgdorm.runtime._primitives._wire_proto")
    wb = importlib.import_module("pgdorm.runtime._primitives._wire_batch")
    ws = importlib.import_module("pgdorm.runtime._primitives._wire_stream")
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")
    wire_mod = importlib.import_module("pgdorm.runtime._primitives._wire")

    async def _run() -> None:
        # _wire_proto.send_cancel_request OSError catch (unix socket path that does not exist)
        await wp.send_cancel_request("/nonexistent/pgdorm_cancel.sock", 5432, 1, 2)

        # _wire_stream._step_stream_msg TAG_NO_DATA with PreparedEntry
        entry = wb.PreparedEntry(name="p_nodata")
        st = ws._StreamState()
        assert (
            ws._step_stream_msg(wp.TAG_NO_DATA, b"", entry, is_target=True, batch_size=10, st=st)
            is None
        )
        assert entry.columns == ()

        # pop_frames_until_ready: partial frame, notification, RFQ with empty & non-empty payload
        proto = wp.PgWireProtocol()
        assert proto.pop_frames_until_ready() == []
        proto.data_received(b"Z\x00\x00\x00\x05")  # incomplete 1 byte short
        assert proto._try_pop_frame() is None
        assert proto.pop_frames_until_ready() == []
        proto.data_received(b"T")
        assert proto.pop_frames_until_ready() == [(wp.TAG_READY_FOR_QUERY, b"T")]
        assert proto.tx_status == b"T"

        notify_payload = b"\x00\x00\x00\x07ch\x00hi\x00"
        notify_frame = (
            bytes([wp.TAG_NOTIFICATION])
            + len(notify_payload + b"1234").to_bytes(4, "big")
            + notify_payload
        )
        empty_rfq = bytes([wp.TAG_READY_FOR_QUERY]) + (4).to_bytes(4, "big")
        proto._buf.extend(notify_frame + empty_rfq)
        assert proto.pop_frames_until_ready() == [(wp.TAG_READY_FOR_QUERY, b"")]
        assert len(proto.notifications) == 1

        # read_batch_frames awaits socket when empty, then returns buffered frames
        async def _feed_later() -> None:
            await asyncio.sleep(0)
            proto.data_received(bytes([wp.TAG_READY_FOR_QUERY]) + (5).to_bytes(4, "big") + b"I")

        feeder = asyncio.create_task(_feed_later())
        frames = await proto.read_batch_frames()
        await feeder
        assert frames == [(wp.TAG_READY_FOR_QUERY, b"I")]

        # BatchReader.feed multi-chunk (returns False before RFQ, handles DataRow/Error/trailing)
        s0 = wt.WireStmt(sql="SELECT 1")
        reader = wb.BatchReader([s0], [(None, False, False)], 0)
        assert reader.feed([(wp.TAG_DATA_ROW, b"\x00\x00")]) is False
        assert reader.feed([(wp.TAG_COMMAND_COMPLETE, b"SELECT 1\x00")]) is False
        assert reader.feed([(wp.TAG_DATA_ROW, b"\x00\x00"), (wp.TAG_READY_FOR_QUERY, b"I")]) is True
        assert len(reader.results) == 1

        # PgConnection PG 18 capability gating + 0A000 bypass SQL cache
        hs18 = wt.HandshakeResult(
            backend_pid=1,
            backend_secret=2,
            server_version="18.1",
            server_version_num=180001,
            tls_active=False,
            channel_binding=False,
            is_read_only=False,
        )
        conn = wire_mod.PgConnection(
            proto,
            hs18,
            prepared_statements=True,
            prepare_threshold=1,
        )
        with pytest.raises(RuntimeError, match="requires PostgreSQL 19"):
            await conn.execute_batch([wt.WireStmt(sql="SELECT 1", requires_pg19=True)])
        conn._handle_batch_err_cache([], "0A000", "SELECT 42")
        assert "SELECT 42" in conn._bypass_sqls
        conn._handle_batch_err_cache([], "26000", "SELECT 99")
        assert "SELECT 99" not in conn._bypass_sqls
        _, planned_b, _ = conn.plan_batch_frames([wt.WireStmt(sql="SELECT 42")])
        assert planned_b == [(None, False, True)]

    asyncio.run(_run())

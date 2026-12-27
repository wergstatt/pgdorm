"""Unit tests for fail-closed pool/transaction guardrails and typed LISTEN/NOTIFY codecs."""

import importlib
import inspect
import subprocess
import sys
from dataclasses import FrozenInstanceError, dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from pgdorm.enums import IsolationLevel, PoolMode
from pgdorm.model import Extension
from pgdorm.runtime import DualPool, Notification, ReadPool, RetryPolicy, TxOptions

pytestmark = pytest.mark.unit


class _EventKind(StrEnum):
    CREATED = "created"
    CANCELLED = "cancelled"


@dataclass(frozen=True, kw_only=True, slots=True)
class _NestedMeta:
    region: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _BookingEventDc:
    event_id: UUID
    kind: _EventKind
    amount: Decimal
    occurred_at: datetime
    stay_date: date
    cutoff: time
    meta: _NestedMeta
    note: str | None = None
    optional_uid: UUID | None = None
    mixed: int | str = 1
    extra_tag: str = "default"


class _BookingEventModel(BaseModel):
    event_id: UUID
    kind: _EventKind
    amount: Decimal
    note: str | None = None


async def test_pool_connect_fail_closed_guardrails() -> None:
    dsn = "postgresql://u:p@127.0.0.1:1/db"

    async def _hook(conn: object) -> None:
        _ = conn

    cfg_default = pgd.PoolConfig()
    assert cfg_default.acquire_timeout == 30.0
    assert cfg_default.prepare_threshold == 1
    assert cfg_default.stmt_cache_capacity == 256
    assert cfg_default.test_before_acquire is False
    with pytest.raises(FrozenInstanceError):
        cfg_default.prepare_threshold = 2  # ty: ignore[invalid-assignment]

    connect_params = list(inspect.signature(pgd.Pool.connect).parameters.values())
    assert len(connect_params) == 7
    assert "config" in {p.name for p in connect_params}

    for bad_max in (0, -1, True, False):
        with pytest.raises(ValueError, match="max_size must be >= 1"):
            await pgd.Pool.connect(dsn, max_size=bad_max)

    for bad_thresh in (0, -3, True, False):
        with pytest.raises(ValueError, match="prepare_threshold must be >= 1"):
            pgd.PoolConfig(prepare_threshold=bad_thresh)

    for bad_cap in (0, -5, True, False):
        with pytest.raises(ValueError, match="stmt_cache_capacity must be >= 1"):
            pgd.PoolConfig(stmt_cache_capacity=bad_cap)
    with pytest.raises(ValueError, match="stmt_cache_capacity must be <= 4096"):
        pgd.PoolConfig(stmt_cache_capacity=4097)
    assert pgd.PoolConfig(stmt_cache_capacity=1).stmt_cache_capacity == 1
    assert pgd.PoolConfig(stmt_cache_capacity=4096).stmt_cache_capacity == 4096

    for bad_int in (0, -1, True, False):
        with pytest.raises(ValueError, match="max_queries must be >= 1"):
            pgd.PoolConfig(max_queries=bad_int)

    for bad_wait in (-1, True, False):
        with pytest.raises(ValueError, match="max_waiting must be >= 0"):
            pgd.PoolConfig(max_waiting=bad_wait)
    assert pgd.PoolConfig(max_waiting=0).max_waiting == 0

    for field_name in ("acquire_timeout", "max_lifetime", "idle_timeout"):
        for bad_val in (
            0,
            -0.5,
            float("nan"),
            float("inf"),
            float("-inf"),
            timedelta(0),
            timedelta(seconds=-1),
        ):
            with pytest.raises(ValueError, match=f"{field_name} must be a finite duration > 0"):
                pgd.PoolConfig(**{field_name: bad_val})  # ty: ignore[invalid-argument-type]
        for bad_type in (True, False, "5s"):
            with pytest.raises(TypeError, match=f"{field_name} must be float seconds or timedelta"):
                pgd.PoolConfig(**{field_name: bad_type})  # ty: ignore[invalid-argument-type]

    valid_cfg = pgd.PoolConfig(
        acquire_timeout=timedelta(seconds=5),
        max_lifetime=timedelta(minutes=1),
        idle_timeout=15.0,
        max_queries=100,
        max_waiting=32,
        prepare_threshold=2,
        stmt_cache_capacity=100,
        oauth_token="jwt-token",
    )
    assert valid_cfg.max_queries == 100
    assert valid_cfg.max_waiting == 32
    assert valid_cfg.stmt_cache_capacity == 100
    assert valid_cfg.oauth_token == "jwt-token"
    assert cfg_default.oauth_token is None

    with pytest.raises(TypeError, match="oauth_token must be a str"):
        await pgd.Pool.connect(
            dsn,
            config=pgd.PoolConfig(oauth_token=123),  # ty: ignore[invalid-argument-type]
        )

    with pytest.raises(ValueError, match="after_connect is incompatible with pool_mode"):
        await pgd.Pool.connect(
            dsn,
            pool_mode=PoolMode.TRANSACTION,
            config=pgd.PoolConfig(after_connect=_hook),
        )


async def test_pool_direct_construction_dual_pool_and_retry_policy_guardrails() -> None:
    dsn = "postgresql://u:p@127.0.0.1:1/db"

    with pytest.raises(
        TypeError,
        match=r"Use `await pg\.Pool\.connect\(dsn\)` to open a Pool instead of calling Pool\(dsn\)",
    ):
        pgd.Pool(dsn)  # ty: ignore[invalid-argument-type]

    with pytest.raises(
        TypeError,
        match=(
            r"Use `await pg\.ReadPool\.connect\(dsn\)` to open a ReadPool "
            r"instead of calling ReadPool\(dsn\)"
        ),
    ):
        ReadPool(dsn)  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match=r"Pool\(\) cannot be constructed directly from NoneType"):
        pgd.Pool(None)  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match=r"ReadPool\(\) cannot be constructed directly from int"):
        ReadPool(123)  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match=r"Use `await pg\.DualPool\.connect\(tx_dsn, direct_dsn\)`"):
        DualPool(dsn, dsn)  # ty: ignore[invalid-argument-type]

    with pytest.raises(ValueError, match="max_size must be >= 1"):
        await DualPool.connect(dsn, dsn, tx_max_size=0)

    policy = RetryPolicy()
    assert (policy.max_attempts, policy.base_delay, policy.max_delay) == (3, 0.05, 1.0)
    td_policy = RetryPolicy(
        max_attempts=4,
        base_delay=timedelta(milliseconds=50),
        max_delay=timedelta(seconds=2),
    )
    assert td_policy.base_delay == timedelta(milliseconds=50)
    with pytest.raises(FrozenInstanceError):
        policy.max_attempts = 5  # ty: ignore[invalid-assignment]
    with pytest.raises(ValueError, match="max_attempts must be >= 1"):
        RetryPolicy(max_attempts=0)
    with pytest.raises(ValueError, match="base_delay must be a finite duration >= 0"):
        RetryPolicy(base_delay=-0.1)
    with pytest.raises(ValueError, match="max_delay must be a finite duration >= 0"):
        RetryPolicy(max_delay=-1.0)
    with pytest.raises(TypeError, match="base_delay must be float seconds or timedelta"):
        RetryPolicy(base_delay="50ms")  # ty: ignore[invalid-argument-type]

    stub_pool = pgd.Pool.__new__(pgd.Pool)
    with pytest.raises(TypeError, match="retry must be a RetryPolicy instance"):
        await stub_pool.retry_transaction(
            lambda _tx: _noop_coro(),
            retry="bad",  # ty: ignore[invalid-argument-type]
        )


async def _noop_coro() -> None:
    return None


def test_registry_extension_extraction_and_merging() -> None:
    from tests.test_support.dorm import Region

    ext_mod = importlib.import_module("pgdorm.runtime._exec._extensions")
    extract = ext_mod.extract_registry_extensions
    merge = ext_mod.merge_extension_specs

    ext_default = Extension("btree_gist")
    ext_custom = Extension("btree_gist", schema="extensions")
    ext_other = Extension("btree_gist", schema="alt_ext")
    ext_trgm = Extension("pg_trgm", schema="ext")

    reg_a = pgd.Registry(Region, extensions=(ext_custom,))
    reg_b = pgd.Registry(Region, extensions=(ext_custom, ext_trgm)).freeze()
    assert extract((Region, reg_a, reg_b)) == (ext_custom, ext_trgm)

    reg_conflict = pgd.Registry(Region, extensions=(ext_other,))
    with pytest.raises(pgd.SchemaLintError, match="Conflicting pg\\.Extension definitions"):
        extract((reg_a, reg_conflict))

    # Explicit custom schema overrides default auto-detected spec, and vice versa.
    assert merge((ext_custom,), (ext_custom,)) == (ext_custom,)
    assert merge((ext_custom,), (ext_default,)) == (ext_custom,)
    assert merge((ext_default,), (ext_custom,)) == (ext_custom,)
    assert merge((), (ext_default, ext_trgm)) == (ext_default, ext_trgm)
    with pytest.raises(pgd.SchemaLintError, match="Conflicting pg\\.Extension definitions"):
        merge((ext_custom,), (ext_other,))


def test_tx_deferrable_guardrail() -> None:
    tx_mod = importlib.import_module("pgdorm.runtime._exec._tx")
    tx_settings_mod = importlib.import_module("pgdorm.runtime._exec._tx_settings")
    tx_ctx = tx_mod._TxContext
    resolve = tx_settings_mod.resolve_tx_options

    for iso in (None, IsolationLevel.REPEATABLE_READ, IsolationLevel.READ_COMMITTED):
        with pytest.raises(ValueError, match="deferrable=True requires"):
            TxOptions(isolation=iso, read_only=True, deferrable=True)

    ser_def = TxOptions(isolation=IsolationLevel.SERIALIZABLE, deferrable=True)
    with pytest.raises(ValueError, match="deferrable=True requires"):
        resolve(ser_def, read_only=False)
    for bad_sp in (-1, True, False):
        with pytest.raises(ValueError, match="max_savepoints must be >= 0"):
            TxOptions(max_savepoints=bad_sp)

    resolved_ro = resolve(ser_def, force_read_only=True)
    assert resolved_ro.read_only is True
    assert resolved_ro.deferrable is True

    valid = tx_ctx(
        object(),  # ty: ignore[invalid-argument-type]
        search_path=None,
        pool_mode=PoolMode.DIRECT,
        options=TxOptions(
            isolation=IsolationLevel.SERIALIZABLE,
            read_only=True,
            deferrable=True,
        ),
    )
    assert valid._options.deferrable is True

    # Typed TxOptions timeout validation, formatting, conflict detection, and scoped merging
    for field_name in (
        "statement_timeout",
        "lock_timeout",
        "idle_in_transaction_session_timeout",
    ):
        for bad_type in (10, 1.5, "10s", True):
            with pytest.raises(TypeError, match=f"{field_name} must be a datetime\\.timedelta"):
                TxOptions(**{field_name: bad_type})  # ty: ignore[invalid-argument-type]
        for bad_val in (timedelta(0), timedelta(milliseconds=-1)):
            with pytest.raises(ValueError, match=f"{field_name} must be > 0"):
                TxOptions(**{field_name: bad_val})  # ty: ignore[invalid-argument-type]

    timed = TxOptions(
        statement_timeout=timedelta(seconds=10),
        lock_timeout=timedelta(microseconds=200),
        idle_in_transaction_session_timeout=timedelta(seconds=5),
    )
    ctx_timed = tx_ctx(
        object(),  # ty: ignore[invalid-argument-type]
        search_path=None,
        pool_mode=PoolMode.DIRECT,
        options=timed,
    )
    assert ctx_timed._local_settings == [
        ("statement_timeout", "10000ms"),
        ("lock_timeout", "1ms"),
        ("idle_in_transaction_session_timeout", "5000ms"),
    ]

    with pytest.raises(ValueError, match="Cannot combine TxOptions\\.statement_timeout"):
        tx_ctx(
            object(),  # ty: ignore[invalid-argument-type]
            search_path=None,
            pool_mode=PoolMode.DIRECT,
            options=TxOptions(
                statement_timeout=timedelta(seconds=2),
                local_settings={"statement_timeout": "1s"},
            ),
        )

    scoped_opts = tx_settings_mod.prepare_scoped_tx_options(
        (("role", "app_reader"), ("lock_timeout", "500ms")),
        TxOptions(lock_timeout=timedelta(seconds=3), local_settings={"app.k": "v"}),
    )
    assert scoped_opts.local_settings is not None
    assert list(scoped_opts.local_settings.items()) == [
        ("role", "app_reader"),
        ("lock_timeout", "3000ms"),
        ("app.k", "v"),
    ]
    with pytest.raises(ValueError, match="Cannot combine TxOptions\\.lock_timeout"):
        tx_settings_mod.prepare_scoped_tx_options(
            (("role", "app_reader"),),
            TxOptions(lock_timeout=timedelta(seconds=3), local_settings={"lock_timeout": "1s"}),
        )


def test_trace_module_is_lazily_imported_on_startup() -> None:
    import inspect

    import pgdorm.query as pg_query
    import pgdorm.runtime as pg_runtime

    assert pg_runtime.StageOptions is pg_query.StageOptions
    assert inspect.signature(pgd.Pool.exists) == inspect.signature(pgd.DualPool.exists)
    for method in (
        "get",
        "one_or_none",
        "exists",
        "update",
        "transaction",
        "read_transaction",
        "retry_transaction",
        "explain",
    ):
        pool_params = [
            (p.name, p.kind, p.default)
            for p in inspect.signature(getattr(pgd.Pool, method)).parameters.values()
        ]
        dual_params = [
            (p.name, p.kind, p.default)
            for p in inspect.signature(getattr(pgd.DualPool, method)).parameters.values()
        ]
        assert pool_params == dual_params, f"signature mismatch on {method}"

    res = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                "import pgdorm\n"
                "for mod in ('typer', 'rich', 'psycopg', 'pytest', 'testcontainers', "
                "'xml.etree.ElementTree'):\n"
                "    assert mod not in sys.modules, f'{mod} imported by pgdorm'\n"
                "import pgdorm.query, pgdorm.runtime, pgdorm.typing, pgdorm.testing\n"
                "for mod in ('typer', 'rich', 'psycopg', 'pytest', 'testcontainers', "
                "'xml.etree.ElementTree'):\n"
                "    assert mod not in sys.modules, f'{mod} imported eagerly'\n"
                "_ = pgdorm.runtime.ExplainPlan\n"
                "_ = pgdorm.runtime.Trace\n"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_local_settings_normalization_for_typed_settings_and_strings() -> None:
    from tests.test_support.dorm import TaskKindType

    tx_mod = importlib.import_module("pgdorm.runtime._exec._tx_settings")
    normalize = tx_mod._normalize_local_settings
    dorm_id = pgd.setting("app.dormitory_id", int)
    role_name = pgd.setting("app.role", str)
    flag = pgd.setting("app.strict", bool)
    uid_setting = pgd.setting("app.trace_id", UUID)
    budget = pgd.setting("app.budget", Decimal)
    task_kind = pgd.setting("app.task_kind", TaskKindType)
    uid = pgd.new_uuidv7()

    assert normalize(None) is None
    assert normalize({}) is None
    assert normalize(
        {
            dorm_id: 7,
            role_name: "desk",
            flag: True,
            uid_setting: uid,
            budget: Decimal("12.50"),
            task_kind: TaskKindType.CLEANING,
            "statement_timeout": "2s",
        }
    ) == [
        ("app.dormitory_id", "7"),
        ("app.role", "desk"),
        ("app.strict", "true"),
        ("app.trace_id", str(uid)),
        ("app.budget", "12.50"),
        ("app.task_kind", str(int(TaskKindType.CLEANING))),
        ("statement_timeout", "2s"),
    ]

    with pytest.raises(TypeError, match="expects int, got str"):
        normalize({dorm_id: "7"})
    with pytest.raises(TypeError, match="expects str, got int"):
        normalize({"app.role": 42})
    with pytest.raises(TypeError, match="key must be str or Setting"):
        normalize({123: "bad"})  # ty: ignore[invalid-argument-type]


def test_notify_payload_encoding_and_size_limit() -> None:
    listen_mod = importlib.import_module("pgdorm.runtime._primitives._listen")
    encode = listen_mod.encode_notify_payload

    assert encode("plain-text") == "plain-text"
    assert encode("a" * 8000) == "a" * 8000

    with pytest.raises(ValueError, match="8000-byte UTF-8 limit"):
        encode("a" * 8001)

    # Multi-byte UTF-8 counts bytes, not code points (2001 * 4 = 8004 bytes > 8000)
    with pytest.raises(ValueError, match="8004 bytes"):
        encode("🐘" * 2001)

    with pytest.raises(TypeError, match="str, dataclass instance, or Pydantic model"):
        encode(12345)  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match="str, dataclass instance, or Pydantic model"):
        encode(_BookingEventDc)

    uid = pgd.new_uuidv7()
    dc_ev = _BookingEventDc(
        event_id=uid,
        kind=_EventKind.CREATED,
        amount=Decimal("42.50"),
        occurred_at=datetime(2026, 5, 1, 10, 30, tzinfo=UTC),
        stay_date=date(2026, 5, 2),
        cutoff=time(14, 0),
        meta=_NestedMeta(region="EU"),
        note=None,
        optional_uid=uid,
        mixed="ok",
    )
    encoded_dc = encode(dc_ev)
    assert str(uid) in encoded_dc

    model_ev = _BookingEventModel(
        event_id=uid,
        kind=_EventKind.CANCELLED,
        amount=Decimal("19.95"),
        note="refunded",
    )
    encoded_model = encode(model_ev)
    assert '"refunded"' in encoded_model


def test_payload_decoders_dataclass_pydantic_and_zero_pydantic_cold_start() -> None:
    listen_mod = importlib.import_module("pgdorm.runtime._primitives._listen")
    encode = listen_mod.encode_notify_payload
    build_decoder = listen_mod.build_payload_decoder

    assert build_decoder(None)("raw") == "raw"
    assert build_decoder(str)("raw") == "raw"

    uid = pgd.new_uuidv7()
    dc_ev = _BookingEventDc(
        event_id=uid,
        kind=_EventKind.CREATED,
        amount=Decimal("42.50"),
        occurred_at=datetime(2026, 5, 1, 10, 30, tzinfo=UTC),
        stay_date=date(2026, 5, 2),
        cutoff=time(14, 0),
        meta=_NestedMeta(region="EU"),
        note=None,
        optional_uid=uid,
        mixed="ok",
    )
    dc_decoder = build_decoder(_BookingEventDc)
    assert dc_decoder(encode(dc_ev)) == dc_ev

    with pytest.raises(TypeError, match="Expected JSON object payload"):
        dc_decoder("[1, 2, 3]")

    model_ev = _BookingEventModel(
        event_id=uid,
        kind=_EventKind.CANCELLED,
        amount=Decimal("19.95"),
        note="refunded",
    )
    pyd_decoder = build_decoder(_BookingEventModel)
    assert pyd_decoder(encode(model_ev)) == model_ev

    with pytest.raises(TypeError, match=r"listen\(into=\.\.\.\) requires"):
        build_decoder(int)

    note = Notification(pid=1, channel="orders", payload="hi")
    assert note.reconnected is False
    reconn_note = Notification(pid=1, channel="orders", payload=model_ev, reconnected=True)
    assert reconn_note.reconnected is True

    # Decoding a stdlib @dataclass must never import pydantic
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                "from dataclasses import dataclass\n"
                "import pgdorm\n"
                "from pgdorm.runtime._primitives import _listen\n"
                "@dataclass(frozen=True, kw_only=True, slots=True)\n"
                "class Ev:\n    x: int\n"
                "dec = _listen.build_payload_decoder(Ev)\n"
                "assert dec(_listen.encode_notify_payload(Ev(x=7))) == Ev(x=7)\n"
                "assert 'pydantic' not in sys.modules\n"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_typed_channel_and_discriminated_union_validation() -> None:
    from typing import Annotated, Literal

    from pydantic import BaseModel, Field, ValidationError

    listen_mod = importlib.import_module("pgdorm.runtime._primitives._listen")

    class _Created(BaseModel):
        kind: Literal["created"] = "created"
        guest_id: int

    class _Deleted(BaseModel):
        kind: Literal["deleted"] = "deleted"
        guest_id: int

    type _GuestEvent = Annotated[_Created | _Deleted, Field(discriminator="kind")]

    # Channel name validation: empty, non-str, NUL byte, >63 UTF-8 bytes
    for bad_name in ("", 123, "bad\x00name", "a" * 64, "🐘" * 16):
        with pytest.raises(ValueError, match="Channel name"):
            pgd.Channel(bad_name)  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match="Channel payload_type"):
        pgd.Channel("bad_schema", int)

    raw_ch = pgd.Channel("raw_events")
    assert raw_ch == pgd.Channel("raw_events", str)
    assert raw_ch != "raw_events"
    assert "raw_events" in repr(raw_ch)
    with pytest.raises(AttributeError, match="immutable"):
        raw_ch.name = "other"  # ty: ignore[invalid-assignment]
    with pytest.raises(AttributeError, match="immutable"):
        del raw_ch.name  # ty: ignore[invalid-assignment]
    assert listen_mod.resolve_notify(raw_ch, "hello") == ("raw_events", "hello")
    with pytest.raises(TypeError, match="expects str payload"):
        listen_mod.resolve_notify(raw_ch, 123)

    # Dataclass channel validates instance type and never imports pydantic
    dc_ch = pgd.Channel("meta_ch", _NestedMeta)
    assert listen_mod.resolve_notify(dc_ch, _NestedMeta(region="PT"))[0] == "meta_ch"
    assert dc_ch.build_decoder()('{"region": "PT"}') == _NestedMeta(region="PT")
    with pytest.raises(TypeError, match="expects _NestedMeta payload"):
        listen_mod.resolve_notify(dc_ch, "not-a-dc")

    # Annotated dataclass also routes through Pydantic TypeAdapter cleanly
    ann_dc = Annotated[_NestedMeta, "tag"]
    assert listen_mod.build_payload_decoder(ann_dc)('{"region": "DE"}') == _NestedMeta(region="DE")

    # Discriminated union PEP 695 alias works in both Channel and listen(into=...)
    ev_ch = pgd.Channel[_GuestEvent]("guest_events", _GuestEvent)
    ev1 = _Created(guest_id=7)
    ev2 = _Deleted(guest_id=9)
    ch_name, wire1 = listen_mod.resolve_notify(ev_ch, ev1)
    assert ch_name == "guest_events"
    _, wire2 = listen_mod.resolve_notify(ev_ch, ev2)
    dec = ev_ch.build_decoder()
    assert dec(wire1) == ev1
    assert dec(wire2) == ev2
    assert listen_mod.build_payload_decoder(_GuestEvent)(wire1) == ev1

    with pytest.raises(ValidationError):
        listen_mod.resolve_notify(ev_ch, {"kind": "unknown", "guest_id": 1})

    # resolve_listen enforces single Channel and forbids conflicting into=
    names, ch_dec = listen_mod.resolve_listen(ev_ch, (), None)
    assert names == ["guest_events"]
    assert ch_dec(wire2) == ev2
    with pytest.raises(TypeError, match="single typed Channel"):
        listen_mod.resolve_listen(ev_ch, ("extra",), None)
    with pytest.raises(TypeError, match="do not pass into="):
        listen_mod.resolve_listen(ev_ch, (), _Created)
    str_names, str_dec = listen_mod.resolve_listen("ch_a", ("ch_b",), None)
    assert str_names == ["ch_a", "ch_b"]
    assert str_dec("ok") == "ok"


async def test_listener_accepts_channel_objects() -> None:
    import pgdorm.runtime as pg_runtime

    calls: list[tuple[str, str]] = []

    class _FakeRustListener:
        async def listen(self, channel: str) -> None:
            calls.append(("listen", channel))

        async def unlisten(self, channel: str) -> None:
            calls.append(("unlisten", channel))

    ch = pgd.Channel("events_ch")
    listener: pg_runtime.Listener[str] = pg_runtime.Listener(
        _FakeRustListener(),  # ty: ignore[invalid-argument-type]
        decoder=lambda s: s,
    )
    await listener.listen(ch)
    await listener.unlisten(ch)
    await listener.listen("raw_ch")
    await listener.unlisten("raw_ch")
    assert calls == [
        ("listen", "events_ch"),
        ("unlisten", "events_ch"),
        ("listen", "raw_ch"),
        ("unlisten", "raw_ch"),
    ]


async def test_listener_recv_clamps_sub_ms_timeout_and_runtime_exports_versions() -> None:
    import pgdorm.runtime as pg_runtime

    seen_ms: list[int | None] = []

    class _FakeRustListener:
        async def recv(self, *, timeout_ms: int | None = None) -> None:
            seen_ms.append(timeout_ms)

    listener: pg_runtime.Listener[str] = pg_runtime.Listener(
        _FakeRustListener(),  # ty: ignore[invalid-argument-type]
        decoder=lambda s: s,
    )
    assert await listener.recv(timeout=None) is None
    assert await listener.recv(timeout=0) is None
    assert await listener.recv(timeout=0.0) is None
    assert await listener.recv(timeout=0.0001) is None
    assert await listener.recv(timeout=timedelta(microseconds=200)) is None
    assert await listener.recv(timeout=timedelta(milliseconds=25)) is None
    assert seen_ms == [None, 0, 0, 1, 1, 25]

    assert pg_runtime.engine_version() == pgd.__version__
    assert pg_runtime.min_postgres_version() >= 180_000
    assert not hasattr(pgd, "engine_version")
    assert not hasattr(pgd, "min_postgres_version")


async def test_copy_in_temp_drop_rejected_outside_transaction_and_scoped_retry_validation() -> None:
    retry_mod = importlib.import_module("pgdorm.runtime._exec._retry")
    write_mod = importlib.import_module("pgdorm.runtime._exec._write_executor")
    from tests.test_support.dorm import Guest, StageGuestFeed

    write_mod.reject_temp_drop_copy_outside_tx(Guest)
    with pytest.raises(pgd.QueryBuildError, match=r"temp=OnCommit\.DROP.*pool\.transaction"):
        write_mod.reject_temp_drop_copy_outside_tx(StageGuestFeed)

    ext_mod = importlib.import_module("pgdorm.runtime._exec._extensions")
    with pytest.raises(TypeError, match="does not accept a bare list"):
        ext_mod.unpack_schema_targets(
            ([Guest],),  # ty: ignore[invalid-argument-type]
            method_name="create_all",
        )

    async def _noop(_tx: object) -> None:
        return None

    bad_retry: object = "3"
    with pytest.raises(TypeError, match="RetryPolicy"):
        await retry_mod.run_retry_transaction(
            lambda: None,  # ty: ignore[invalid-argument-type]
            _noop,
            retry=bad_retry,  # ty: ignore[invalid-argument-type]
        )


async def test_pool_config_startup_timeouts_validation_and_tx_pooler_guard() -> None:
    dsn = "postgresql://u:p@127.0.0.1:1/db"
    default_cfg = pgd.PoolConfig()
    assert default_cfg.statement_timeout is None
    assert default_cfg.lock_timeout is None
    assert default_cfg.idle_in_transaction_session_timeout is None
    assert default_cfg.startup_timeout_pairs() == ()
    assert default_cfg.startup_timeout_options() is None

    for field_name in (
        "statement_timeout",
        "lock_timeout",
        "idle_in_transaction_session_timeout",
    ):
        for bad_val in (
            0,
            -0.5,
            float("nan"),
            float("inf"),
            timedelta(0),
            timedelta(seconds=-1),
        ):
            with pytest.raises(ValueError, match=f"{field_name} must be a finite duration > 0"):
                pgd.PoolConfig(**{field_name: bad_val})  # ty: ignore[invalid-argument-type]
        for bad_type in (True, False, "5s"):
            with pytest.raises(TypeError, match=f"{field_name} must be float seconds or timedelta"):
                pgd.PoolConfig(**{field_name: bad_type})  # ty: ignore[invalid-argument-type]

    cfg = pgd.PoolConfig(
        statement_timeout=timedelta(seconds=30),
        lock_timeout=timedelta(microseconds=200),
        idle_in_transaction_session_timeout=45.0,
    )
    assert cfg.startup_timeout_pairs() == (
        ("statement_timeout", "30000ms"),
        ("lock_timeout", "1ms"),
        ("idle_in_transaction_session_timeout", "45000ms"),
    )
    assert cfg.startup_timeout_options() == (
        "-c statement_timeout=30000ms -c lock_timeout=1ms "
        "-c idle_in_transaction_session_timeout=45000ms"
    )

    with pytest.raises(ValueError, match=r"PoolConfig timeout settings.*PoolMode\.TRANSACTION"):
        await pgd.Pool.connect(
            dsn,
            pool_mode=PoolMode.TRANSACTION,
            config=pgd.PoolConfig(statement_timeout=5.0),
        )

    with pytest.raises(ValueError, match=r"PoolConfig timeout settings.*PoolMode\.TRANSACTION"):
        await DualPool.connect(
            dsn,
            dsn,
            tx_config=pgd.PoolConfig(lock_timeout=timedelta(seconds=2)),
        )

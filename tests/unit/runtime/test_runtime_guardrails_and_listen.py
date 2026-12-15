"""Unit tests for fail-closed pool/transaction guardrails and typed LISTEN/NOTIFY codecs."""

import importlib
import inspect
import subprocess
import sys
from dataclasses import FrozenInstanceError, dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

import pytest
from pydantic import BaseModel

import pgdorm as pg
from pgdorm.enums import IsolationLevel, PoolMode
from pgdorm.runtime import Notification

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

    cfg_default = pg.PoolConfig()
    assert cfg_default.acquire_timeout == 30.0
    assert cfg_default.prepare_threshold == 1
    assert cfg_default.test_before_acquire is False
    with pytest.raises(FrozenInstanceError):
        cfg_default.prepare_threshold = 2  # ty: ignore[invalid-assignment]

    connect_params = list(inspect.signature(pg.Pool.connect).parameters.values())
    assert len(connect_params) == 7
    assert "config" in {p.name for p in connect_params}

    for bad_max in (0, -1, True, False):
        with pytest.raises(ValueError, match="max_size must be >= 1"):
            await pg.Pool.connect(dsn, max_size=bad_max)

    for bad_thresh in (0, -3, True, False):
        with pytest.raises(ValueError, match="prepare_threshold must be >= 1"):
            pg.PoolConfig(prepare_threshold=bad_thresh)

    for bad_int in (0, -1, True, False):
        with pytest.raises(ValueError, match="max_queries must be >= 1"):
            pg.PoolConfig(max_queries=bad_int)

    for bad_wait in (-1, True, False):
        with pytest.raises(ValueError, match="max_waiting must be >= 0"):
            pg.PoolConfig(max_waiting=bad_wait)
    assert pg.PoolConfig(max_waiting=0).max_waiting == 0

    for field_name in ("acquire_timeout", "max_lifetime", "idle_timeout"):
        for bad_flt in (0, -0.5, float("nan"), float("inf"), float("-inf"), True, False):
            with pytest.raises(ValueError, match=f"{field_name} must be a finite number > 0"):
                pg.PoolConfig(**{field_name: bad_flt})  # ty: ignore[invalid-argument-type]

    valid_cfg = pg.PoolConfig(
        acquire_timeout=5.0,
        max_lifetime=60.0,
        idle_timeout=15.0,
        max_queries=100,
        max_waiting=32,
        prepare_threshold=2,
    )
    assert valid_cfg.max_queries == 100
    assert valid_cfg.max_waiting == 32

    with pytest.raises(ValueError, match="after_connect is incompatible with pool_mode"):
        await pg.Pool.connect(
            dsn,
            pool_mode=PoolMode.TRANSACTION,
            config=pg.PoolConfig(after_connect=_hook),
        )


def test_tx_deferrable_guardrail() -> None:
    tx_mod = importlib.import_module("pgdorm.runtime._tx")
    tx_ctx = tx_mod._TxContext

    for iso, ro in (
        (None, False),
        (None, True),
        (IsolationLevel.SERIALIZABLE, False),
        (IsolationLevel.REPEATABLE_READ, True),
        (IsolationLevel.READ_COMMITTED, True),
    ):
        with pytest.raises(ValueError, match="deferrable=True requires"):
            tx_ctx(
                object(),  # ty: ignore[invalid-argument-type]
                search_path=None,
                pool_mode=PoolMode.DIRECT,
                isolation=iso,
                read_only=ro,
                deferrable=True,
                local_settings=None,
            )

    valid = tx_ctx(
        object(),  # ty: ignore[invalid-argument-type]
        search_path=None,
        pool_mode=PoolMode.DIRECT,
        isolation=IsolationLevel.SERIALIZABLE,
        read_only=True,
        deferrable=True,
        local_settings=None,
    )
    assert valid._deferrable is True


def test_local_settings_normalization_for_typed_settings_and_strings() -> None:
    from tests.test_support.dorm import TaskKindType

    tx_mod = importlib.import_module("pgdorm.runtime._tx")
    normalize = tx_mod._normalize_local_settings
    dorm_id = pg.setting("app.dormitory_id", int)
    role_name = pg.setting("app.role", str)
    flag = pg.setting("app.strict", bool)
    uid_setting = pg.setting("app.trace_id", UUID)
    budget = pg.setting("app.budget", Decimal)
    task_kind = pg.setting("app.task_kind", TaskKindType)
    uid = pg.new_uuidv7()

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
    listen_mod = importlib.import_module("pgdorm.runtime._listen")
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

    uid = pg.new_uuidv7()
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
    listen_mod = importlib.import_module("pgdorm.runtime._listen")
    encode = listen_mod.encode_notify_payload
    build_decoder = listen_mod.build_payload_decoder

    assert build_decoder(None)("raw") == "raw"
    assert build_decoder(str)("raw") == "raw"

    uid = pg.new_uuidv7()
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
                "from pgdorm.runtime import _listen\n"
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

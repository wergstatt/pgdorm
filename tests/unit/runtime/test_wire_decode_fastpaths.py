"""Unit tests for release-build guard and direct PyO3 scalar constructors."""

import os
import uuid

import pytest

from bench.metrics import ensure_release_pgdorm
from pgdorm import _pgdorm


@pytest.mark.unit
def test_is_debug_build_returns_bool() -> None:
    flag = _pgdorm.is_debug_build()
    assert isinstance(flag, bool)


@pytest.mark.unit
def test_ensure_release_guard_respects_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PGDORM_BENCH_ALLOW_DEBUG", raising=False)
    ensure_release_pgdorm(allow_debug=True)
    assert os.environ.get("PGDORM_BENCH_ALLOW_DEBUG") == "1"


@pytest.mark.unit
def test_new_uuidv7_direct_slot_construction() -> None:
    generated = [_pgdorm.new_uuidv7() for _ in range(32)]
    for u in generated:
        assert isinstance(u, uuid.UUID)
        assert u.version == 7
        assert u.is_safe is uuid.SafeUUID.unknown
        assert uuid.UUID(bytes=u.bytes) == u
        assert uuid.UUID(int=u.int) == u
    assert generated == sorted(generated)

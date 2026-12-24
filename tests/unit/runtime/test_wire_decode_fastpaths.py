"""Unit tests for release-build guard and direct PyO3 scalar constructors."""

import importlib
import os
import uuid

import pytest

import pgdorm as pgd
from bench.metrics import ensure_release_pgdorm


@pytest.mark.unit
def test_is_debug_build_returns_bool() -> None:
    ext = importlib.import_module("pgdorm._pgdorm")
    flag = ext.is_debug_build()
    assert isinstance(flag, bool)


@pytest.mark.unit
def test_ensure_release_guard_respects_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PGDORM_BENCH_ALLOW_DEBUG", raising=False)
    ensure_release_pgdorm(allow_debug=True)
    assert os.environ.get("PGDORM_BENCH_ALLOW_DEBUG") == "1"


@pytest.mark.unit
def test_new_uuidv7_stdlib_monotonic() -> None:
    generated = [pgd.new_uuidv7() for _ in range(32)]
    for u in generated:
        assert isinstance(u, uuid.UUID)
        assert u.version == 7
        assert u.is_safe is uuid.SafeUUID.unknown
        assert uuid.UUID(bytes=u.bytes) == u
        assert uuid.UUID(int=u.int) == u
    assert generated == sorted(generated)
    assert pgd.uuidv7(client_generated=True).client_factory is uuid.uuid7


@pytest.mark.unit
def test_ir_validator_ffi_exports_and_temporal_type_aliases() -> None:
    ext = importlib.import_module("pgdorm._pgdorm")

    ext.validate_pg_operator("=")
    with pytest.raises(ValueError, match="operator"):
        ext.validate_pg_operator("invalid op")

    assert ext.validate_storage_param("fillfactor", "80") == "80"
    assert ext.validate_storage_param("fastupdate", "ON") == "on"
    assert ext.validate_storage_param("mode", "fast") == "'fast'"
    with pytest.raises(ValueError, match="storage parameter"):
        ext.validate_storage_param("Bad-Key", "1")

    ext.validate_custom_pg_type("vector(1536)")
    with pytest.raises(ValueError, match="type"):
        ext.validate_custom_pg_type("not;valid")

    assert ext.RustPgType.parse("time without time zone").canonical == "time"
    assert ext.RustPgType.parse("timestamp without time zone").canonical == "timestamp"
    assert ext.RustPgType.parse("timestamp with time zone").canonical == "timestamptz"

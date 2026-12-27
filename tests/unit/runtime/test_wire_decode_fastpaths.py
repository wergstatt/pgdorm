"""Unit tests for release-build guard and direct scalar/IR validator constructors."""

import os
import uuid

import pytest

import pgdorm as pgd
from bench.metrics import ensure_release_pgdorm
from pgdorm.model import (
    PgType,
    format_storage_param_value,
    validate_custom_pg_type,
    validate_pg_operator,
    validate_storage_param_key,
)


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
def test_ir_validator_exports_and_temporal_type_aliases() -> None:
    validate_pg_operator("=")
    with pytest.raises(ValueError, match="operator"):
        validate_pg_operator("invalid op")

    assert format_storage_param_value(validate_storage_param_key("fillfactor"), "80") == "80"
    assert format_storage_param_value(validate_storage_param_key("fastupdate"), "ON") == "on"
    assert format_storage_param_value(validate_storage_param_key("mode"), "fast") == "'fast'"
    with pytest.raises(ValueError, match="storage parameter"):
        validate_storage_param_key("Bad-Key")

    validate_custom_pg_type("vector(1536)")
    with pytest.raises(ValueError, match="type"):
        validate_custom_pg_type("not;valid")

    assert PgType.parse("time without time zone").canonical == "time"
    assert PgType.parse("timestamp without time zone").canonical == "timestamp"
    assert PgType.parse("timestamp with time zone").canonical == "timestamptz"

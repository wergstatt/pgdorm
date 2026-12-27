"""Unit tests for release-build guard and direct scalar/IR validator constructors."""

import os
import uuid

import pytest

import pgdorm as pgd
from bench.metrics import ensure_release_pgdorm
from pgdorm.model import PgType
from tests.test_support.dorm import Region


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
    assert pgd.InfixOp("=", returns=bool).symbol == "="
    with pytest.raises(pgd.SchemaLintError, match="operator"):
        pgd.InfixOp("invalid op", returns=bool)

    idx_ok = pgd.Index(Region.code, with_={"fillfactor": 80, "fastupdate": True, "mode": "fast"})
    assert dict(idx_ok.storage_params) == {
        "fillfactor": "80",
        "fastupdate": "true",
        "mode": "'fast'",
    }
    with pytest.raises(pgd.SchemaLintError, match="storage parameter"):
        pgd.Index(Region.code, with_={"Bad-Key": "1"})

    assert pgd.CustomType("vector(1536)").pg_type == "vector(1536)"
    with pytest.raises(pgd.SchemaLintError, match="type"):
        pgd.CustomType("not;valid")

    assert PgType.parse("time without time zone").canonical == "time"
    assert PgType.parse("timestamp without time zone").canonical == "timestamp"
    assert PgType.parse("timestamp with time zone").canonical == "timestamptz"

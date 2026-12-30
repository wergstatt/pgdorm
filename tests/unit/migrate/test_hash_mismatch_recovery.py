"""Unit tests for multi-commit snapshot hash discrepancy diagnostics and --accept-schema."""

import importlib
from typing import Any
from uuid import uuid4

import pytest

import pgdorm.migrate as pgdm
from pgdorm.migrate.enums import MigrationModeEnum, MigrationStatusEnum

pytestmark = pytest.mark.unit


def test_format_mismatch_message_and_unverified_history_rendering() -> None:
    hm: Any = importlib.import_module("pgdorm.migrate._exec._hash_mismatch")
    fmt: Any = importlib.import_module("pgdorm.migrate._cli._format")
    ver_mod: Any = importlib.import_module("pgdorm.migrate._exec._verify")
    cat: Any = importlib.import_module("pgdorm.migrate._catalog")

    items = (
        cat.DriftItem(
            kind="add_column", table="visit", detail="Add column visit.held", schema="shop"
        ),
    )
    msg_applied = hm.format_mismatch_message(
        phase="after",
        version="20260102_bbbbbb",
        expected_hash="aaaaaaaaaaaa1111",
        actual_hash="bbbbbbbbbbbb2222",
        items=items,
        applied=True,
    )
    assert "Snapshot hash mismatch after migration '20260102_bbbbbb'" in msg_applied
    assert "recorded as APPLIED (unverified)" in msg_applied
    assert "Add column visit.held" in msg_applied
    assert "--accept-schema 20260102_bbbbbb" in msg_applied

    msg_rolled_back = hm.format_mismatch_message(
        phase="after",
        version="20260102_bbbbbb",
        expected_hash="aaaaaaaaaaaa1111",
        actual_hash="bbbbbbbbbbbb2222",
        items=(),
        applied=False,
    )
    assert "recorded as APPLIED" not in msg_rolled_back
    assert "--accept-schema 20260102_bbbbbb" in msg_rolled_back

    rec_unv = pgdm.MigrationRecord(
        migration_record_id=1,
        target_schema="shop",
        version="20260102_bbbbbb",
        title="add_idx",
        migration_mode_type_id=int(MigrationModeEnum.VERSIONED),
        migration_status_type_id=int(MigrationStatusEnum.APPLIED),
        checksum=uuid4(),
        after_snapshot_hash="bbbbbbbbbbbb2222",
        snapshot_verified=False,
    )
    assert "[unverified]" in fmt.format_history([rec_unv])
    assert fmt.format_record_dict(rec_unv)["snapshot_verified"] is False
    drift_items = ver_mod._out_of_band_drift_items(
        rec_unv, live_hash="bbbbbbbbbbbb2222", prim="shop"
    )
    assert len(drift_items) == 1
    assert drift_items[0].kind == "schema_hash_unverified"
    assert "--accept-schema 20260102_bbbbbb" in drift_items[0].detail


def test_accept_schema_cli_flags_and_after_hash_check_gating() -> None:
    typer_mod: Any = importlib.import_module("pgdorm.migrate._cli._typer_app")
    online_mod: Any = importlib.import_module("pgdorm.migrate._cli._online")
    runner_mod: Any = importlib.import_module("pgdorm.migrate._exec._runner")
    policy_mod: Any = importlib.import_module("pgdorm.migrate._exec._policy")

    parsed, rc = typer_mod.parse_with_typer(
        ["migration", "upgrade", "--accept-schema", "20260102_bbbbbb"]
    )
    assert rc == 0
    assert parsed is not None
    assert parsed.cmd.accept_schema == "20260102_bbbbbb"

    parsed_bad, _ = typer_mod.parse_with_typer(
        ["migration", "upgrade", "--dry-run", "--accept-schema", "20260102_bbbbbb"]
    )
    assert parsed_bad is not None
    with pytest.raises(
        pgdm.MigrationError, match="--accept-schema cannot be combined with --dry-run"
    ):
        online_mod._validate_upgrade_flags(parsed_bad.cmd, parsed_bad.common)

    plan = pgdm.compile_plan((), schema="shop", version="20260102_bbbbbb", title="t")
    ctx_norm = policy_mod.PlanRunContext(
        after_hash_schemas=("shop",), expected_after_hash="abcd1234"
    )
    # Single atomic tx gets in-tx AfterHashCheck; multi-commit and accept_schema do not
    assert (
        runner_mod._build_after_hash_check(plan, ctx_norm, frozenset(), single_atomic_tx=True)
        is not None
    )
    assert (
        runner_mod._build_after_hash_check(plan, ctx_norm, frozenset(), single_atomic_tx=False)
        is None
    )
    ctx_acc = policy_mod.PlanRunContext(
        after_hash_schemas=("shop",), expected_after_hash="abcd1234", accept_schema=True
    )
    assert (
        runner_mod._build_after_hash_check(plan, ctx_acc, frozenset(), single_atomic_tx=True)
        is None
    )

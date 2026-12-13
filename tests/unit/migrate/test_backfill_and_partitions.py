"""Unit tests for PartitionBounds, partition DDL, RunPython(atomic=False), and backfill."""

from datetime import UTC, date, datetime
from decimal import Decimal
from enum import IntEnum
from uuid import UUID

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.query import (
    compile_attach_partition,
    compile_create_partition,
    compile_detach_partition,
)
from tests.test_support.dorm import DoorEvent, DoorEventDefault, KeycardIssue, SecurityAlert

pytestmark = pytest.mark.unit


class _SampleCode(IntEnum):
    ALPHA = 1


def test_partition_bounds_builders_escaping_and_validation() -> None:
    lo_dt = datetime(2026, 5, 1, 0, 0, tzinfo=UTC)
    hi_dt = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    b_range = pgm.PartitionBounds.range(lo_dt, hi_dt)
    assert b_range.to_sql(expected_strategy="RANGE") == (
        "FROM ('2026-05-01T00:00:00+00:00') TO ('2026-06-01T00:00:00+00:00')",
        False,
    )

    b_multi = pgm.PartitionBounds.range(
        (pgm.PartitionBounds.MINVALUE, date(2026, 1, 1)),
        (pgm.PartitionBounds.MAXVALUE, date(2026, 12, 31)),
    )
    assert b_multi.to_sql(expected_strategy="range") == (
        "FROM (MINVALUE, '2026-01-01') TO (MAXVALUE, '2026-12-31')",
        False,
    )

    u = UUID("01900000-0000-7000-8000-000000000001")
    b_list = pgm.PartitionBounds.list(
        "O'Brien", _SampleCode.ALPHA, True, False, Decimal("12.50"), u, None
    )
    assert b_list.to_sql(expected_strategy="LIST") == (
        f"IN ('O''Brien', 1, TRUE, FALSE, 12.50, '{u}', NULL)",
        False,
    )

    b_hash = pgm.PartitionBounds.hash(modulus=4, remainder=2)
    assert b_hash.to_sql(expected_strategy="HASH") == ("WITH (MODULUS 4, REMAINDER 2)", False)

    b_def = pgm.PartitionBounds.default()
    assert b_def.to_sql(expected_strategy="RANGE") == (None, True)

    # Validation errors
    with pytest.raises(ValueError, match="cannot be empty"):
        pgm.PartitionBounds.range((), (1,))
    with pytest.raises(ValueError, match="equal arity"):
        pgm.PartitionBounds.range((1, 2), (3,))
    with pytest.raises(ValueError, match="at least one value"):
        pgm.PartitionBounds.list()
    with pytest.raises(ValueError, match="modulus must be >= 1"):
        pgm.PartitionBounds.hash(modulus=0, remainder=0)
    with pytest.raises(ValueError, match="remainder must satisfy"):
        pgm.PartitionBounds.hash(modulus=4, remainder=4)
    with pytest.raises(ValueError, match="remainder must satisfy"):
        pgm.PartitionBounds.hash(modulus=4, remainder=-1)
    with pytest.raises(ValueError, match="does not match parent table"):
        b_range.to_sql(expected_strategy="LIST")
    with pytest.raises(ValueError, match="only valid in RANGE"):
        pgm.PartitionBounds.list(pgm.PartitionBounds.MINVALUE).to_sql()
    with pytest.raises(ValueError, match="only valid in LIST"):
        pgm.PartitionBounds.range(None, 10).to_sql()
    with pytest.raises(TypeError, match="Unsupported partition bound literal"):
        pgm.PartitionBounds.list(object()).to_sql()  # ty: ignore[invalid-argument-type]


def test_partition_ddl_compilation_create_attach_detach() -> None:
    ddl_range = compile_create_partition(
        DoorEvent,
        name="door_event_2026_05",
        bounds=pgm.PartitionBounds.range(date(2026, 5, 1), date(2026, 6, 1)),
    )
    assert ddl_range.sql == (
        "CREATE TABLE IF NOT EXISTS security.door_event_2026_05 "
        "PARTITION OF security.door_event FOR VALUES FROM ('2026-05-01') TO ('2026-06-01')"
    )

    ddl_list = compile_attach_partition(
        SecurityAlert,
        "security_alert_east",
        bounds=pgm.PartitionBounds.list("EAST", "WEST"),
    )
    assert ddl_list.sql == (
        "ALTER TABLE security.security_alert ATTACH PARTITION "
        "security.security_alert_east FOR VALUES IN ('EAST', 'WEST')"
    )

    ddl_hash = compile_attach_partition(
        KeycardIssue,
        "archive.keycard_issue_p0",
        bounds=pgm.PartitionBounds.hash(modulus=2, remainder=0),
    )
    assert ddl_hash.sql == (
        "ALTER TABLE security.keycard_issue ATTACH PARTITION "
        "archive.keycard_issue_p0 FOR VALUES WITH (MODULUS 2, REMAINDER 0)"
    )

    ddl_def = compile_attach_partition(
        DoorEvent, DoorEventDefault, bounds=pgm.PartitionBounds.default()
    )
    assert ddl_def.sql == (
        "ALTER TABLE security.door_event ATTACH PARTITION security.door_event_default DEFAULT"
    )

    ddl_det_conc = compile_detach_partition(DoorEvent, "door_event_2026_05", concurrently=True)
    assert ddl_det_conc.sql == (
        "ALTER TABLE security.door_event DETACH PARTITION security.door_event_2026_05 CONCURRENTLY"
    )
    ddl_det_fin = compile_detach_partition(
        DoorEvent, DoorEventDefault, concurrently=False, finalize=True
    )
    assert ddl_det_fin.sql == (
        "ALTER TABLE security.door_event DETACH PARTITION security.door_event_default FINALIZE"
    )
    ddl_det_sync = compile_detach_partition(
        DoorEvent, "archive.door_event_old", concurrently=False, finalize=False
    )
    assert ddl_det_sync.sql == (
        "ALTER TABLE security.door_event DETACH PARTITION archive.door_event_old"
    )

    with pytest.raises(ValueError, match="not both"):
        compile_create_partition(
            DoorEvent,
            name="bad",
            bounds=pgm.PartitionBounds.default(),
            for_values="FROM ('2026-01-01') TO ('2026-02-01')",
        )
    with pytest.raises(ValueError, match="does not match parent table"):
        compile_attach_partition(
            SecurityAlert,
            "bad",
            bounds=pgm.PartitionBounds.hash(modulus=2, remainder=0),
        )
    with pytest.raises(ValueError, match="attach_partition requires"):
        compile_attach_partition(DoorEvent, "bad")
    with pytest.raises(ValueError, match="cannot combine"):
        compile_detach_partition(DoorEvent, "bad", concurrently=True, finalize=True)


def test_run_python_non_atomic_and_batched_enum_backfill_compile() -> None:
    async def _non_tx(pool: pg.Pool) -> None:
        del pool

    op = pgm.RunPython(name="chunked_backfill", fn=_non_tx, atomic=False)
    plan = pgm.compile_plan((op,), schema="public", version="20260601_000001", title="backfill")
    assert len(plan.steps) == 1
    assert plan.steps[0].transactional is False
    assert plan.steps[0].sql is None
    rendered = pgm.render_python_migration(plan)
    assert "atomic=False" in rendered

    bf_op = pgm.op_from_dict(
        {
            "op": "backfill_enum_fk",
            "table": "guest",
            "fk_col": "species_type_id",
            "old_col": "species_legacy",
            "type_table": "species_type",
            "type_pk": "species_type_id",
            "batch_size": 500,
        }
    )
    bf_plan = pgm.compile_plan((bf_op,), schema="desk", title="batched_enum")
    assert len(bf_plan.steps) == 1
    assert bf_plan.steps[0].transactional is False
    assert bf_plan.steps[0].sql is None

    bad_bf = pgm.op_from_dict(
        {
            "op": "backfill_enum_fk",
            "table": "guest",
            "fk_col": "species_type_id",
            "old_col": "species_legacy",
            "type_table": "species_type",
            "type_pk": "species_type_id",
            "batch_size": 0,
        }
    )
    with pytest.raises(pgm.MigrationError, match="batch_size must be >= 1"):
        pgm.compile_plan((bad_bf,), schema="desk", title="bad_batch")

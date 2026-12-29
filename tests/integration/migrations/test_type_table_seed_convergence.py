"""Live PostgreSQL tests for TypeTable seed convergence with multi-digit IDs."""

import importlib
import sys
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB

pytestmark = pytest.mark.integration


def _load_type_tables_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mod_name: str) -> Any:
    mod_file = tmp_path / f"{mod_name}.py"
    mod_file.write_text(
        "import pgdorm as pgd\n\n"
        'class WorkflowStateType(pgd.TypeTable, schema="public"):\n'
        "    NONE = 1\n"
        "    SCHEDULED = 2\n"
        "    QUEUED = 3\n"
        "    RUNNING = 4\n"
        "    SUCCESS = 5\n"
        "    FAILED = 6\n"
        "    UP_FOR_RETRY = 7\n"
        "    UP_FOR_RESCHEDULE = 8\n"
        "    UPSTREAM_FAILED = 9\n"
        "    SKIPPED = 10\n"
        "    DEFERRED = 11\n"
        "    REMOVED = 12\n\n"
        'class BoundaryCodeType(pgd.TypeTable, schema="public"):\n'
        "    NINE = 9\n"
        "    TEN = 10\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    return importlib.import_module(mod_name)


async def test_type_table_with_twelve_members_converges_without_repeated_migrations(
    pg_db: TestDB,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_name = "type_table_seed_convergence_models"
    try:
        mod = _load_type_tables_module(tmp_path, monkeypatch, mod_name)
        tables = (mod.WorkflowStateType, mod.BoundaryCodeType)

        first = await pgdm.sync_schema(pg_db, tables, title="init_type_tables")
        assert first is not None

        # Introspected seeds are sorted numerically (1..12 and 9, 10)
        live = await pgdm.introspect_schema(pg_db, type_tables=tables)
        assert [k for k, _ in live.tables["workflow_state_type"].type_seeds] == [
            str(i) for i in range(1, 13)
        ]
        assert live.tables["boundary_code_type"].type_seeds == (("9", "nine"), ("10", "ten"))

        # Plan is empty and check_drift agrees
        plan = await pgdm.plan_migration(pg_db, tables)
        assert plan.is_empty

        drift = await pgdm.check_drift(pg_db, tables=tables)
        assert drift.in_sync

        # Repeated sync is a true no-op and adds no extra ledger row
        before_history = await pgdm.migration_history(pg_db)
        second = await pgdm.sync_schema(pg_db, tables, title="noop_sync")
        assert second is None
        after_history = await pgdm.migration_history(pg_db)
        assert len(after_history) == len(before_history)

        # All 12 seeded rows exist in PostgreSQL
        rows = await pg_db.all(pgd.select(mod.WorkflowStateType))
        assert len(rows) == 12
    finally:
        sys.modules.pop(mod_name, None)

"""Pure unit tests for closed-world schemas and snapshot hashes."""

from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
from tests.test_support.dorm import Guest, Region, Room

pytestmark = pytest.mark.unit


def test_managed_schema_validation_and_app_membership() -> None:
    app = pgdm.MigrationApp(
        schemas=("core", "core", " desk "),
        tables=(Region, Guest),
        extensions=("pg_trgm", "unaccent", "pg_trgm"),
        migrations_dir=Path("custom_migs"),
    )
    assert app.schemas == ("core", "desk")
    assert app.migrations_path == Path("custom_migs")
    assert app.extensions == ("pg_trgm", "unaccent")

    with pytest.raises(ValueError, match="at least one explicit schema"):
        pgdm.MigrationApp(schemas=(), tables=())
    with pytest.raises(ValueError, match="non-empty"):
        pgdm.MigrationApp(schemas=("  ",), tables=())
    with pytest.raises(ValueError, match="reserved"):
        pgdm.MigrationApp(schemas=("_pgdm",), tables=())
    with pytest.raises(ValueError, match="reserved"):
        pgdm.MigrationApp(schemas=("_pgdm",), tables=())
    with pytest.raises(ValueError, match=r"must be listed in MigrationApp\.schemas"):
        pgdm.MigrationApp(schemas=("core",), tables=(), schema="ops")
    with pytest.raises(pgdm.MigrationError, match="Table ops"):
        pgdm.MigrationApp(schemas=("core",), tables=(Room,))


def test_replay_dispatch_tables_cover_every_plan_op_exhaustively() -> None:
    import importlib
    import inspect

    replay_mod = importlib.import_module("pgdorm.migrate._plan._replay")
    replay_tbl_mod = importlib.import_module("pgdorm.migrate._plan._replay_table")

    all_plan_ops = {
        obj
        for name in dir(pgdm)
        if inspect.isclass(obj := getattr(pgdm, name))
        and hasattr(obj, "op_kind")
        and hasattr(obj, "compile_steps")
    }
    state_ops = set(replay_mod._STATE_APPLIERS)
    table_ops = set(replay_tbl_mod._TABLE_MUTATORS)
    noop_ops = set(replay_mod._NOOP_REPLAY_OPS)

    assert not (state_ops & table_ops)
    assert not (state_ops & noop_ops)
    assert not (table_ops & noop_ops)
    assert state_ops | table_ops | noop_ops == all_plan_ops

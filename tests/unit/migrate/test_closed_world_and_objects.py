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
        migrations_dir="custom_migs",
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
        pgdm.MigrationApp(schemas=("_pgdc",), tables=())
    with pytest.raises(ValueError, match=r"must be listed in MigrationApp\.schemas"):
        pgdm.MigrationApp(schemas=("core",), tables=(), schema="ops")
    with pytest.raises(pgdm.MigrationError, match="Table ops"):
        pgdm.MigrationApp(schemas=("core",), tables=(Room,))

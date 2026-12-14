"""Pure unit tests for closed-world schemas and snapshot hashes."""

from pathlib import Path

import pytest

import pgdorm.migrate as pgm
from tests.test_support.dorm import Guest, Region, Room

pytestmark = pytest.mark.unit


def test_managed_schema_validation_and_app_membership() -> None:
    app = pgm.MigrationApp(
        schemas=("core", "core", " desk "),
        tables=(Region, Guest),
        extensions=("pg_trgm", "unaccent", "pg_trgm"),
        migrations_dir="custom_migs",
    )
    assert app.schemas == ("core", "desk")
    assert app.migrations_path == Path("custom_migs")
    assert app.extensions == ("pg_trgm", "unaccent")

    with pytest.raises(ValueError, match="at least one explicit schema"):
        pgm.MigrationApp(schemas=(), tables=())
    with pytest.raises(ValueError, match="non-empty"):
        pgm.MigrationApp(schemas=("  ",), tables=())
    with pytest.raises(ValueError, match="reserved"):
        pgm.MigrationApp(schemas=("_pgdorm",), tables=())
    with pytest.raises(ValueError, match=r"must be listed in MigrationApp\.schemas"):
        pgm.MigrationApp(schemas=("core",), tables=(), schema="ops")
    with pytest.raises(pgm.MigrationError, match="Table ops"):
        pgm.MigrationApp(schemas=("core",), tables=(Room,))

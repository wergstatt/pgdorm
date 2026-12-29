"""MigrationApp and database entrypoint."""

from pathlib import Path

import pgdorm.migrate as pgdm
from dorm.models import SCHEMA

APP = pgdm.MigrationApp(
    SCHEMA,
    migrations=pgdm.discover_migrations(package="dorm.migrations"),
    migrations_dir=Path(__file__).parent / "migrations",
)

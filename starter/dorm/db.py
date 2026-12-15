import pgdorm.migrate as pgm
from dorm.models import SCHEMA

APP = pgm.MigrationApp(
    SCHEMA,
    migrations=pgm.discover_migrations("dorm.migrations"),
)

import pgdorm.migrate as pgm
from dorm.models import TABLES

APP = pgm.MigrationApp(
    schemas=("public",),
    tables=TABLES,
    migrations=pgm.discover_migrations("dorm.migrations"),
)

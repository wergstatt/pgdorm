"""Pytest fixtures backed by disposable PostgreSQL schemas."""

from dorm.models import SCHEMA
from pgdorm.testing import make_db_fixtures

globals().update(make_db_fixtures(SCHEMA))

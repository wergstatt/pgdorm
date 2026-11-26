"""pgdorm: 100%-PostgreSQL (18+) Python ORM powered by Rust and PyO3."""

from pgdorm._pgdorm import engine_version, min_postgres_version

__all__ = ["engine_version", "min_postgres_version"]
__version__ = engine_version()

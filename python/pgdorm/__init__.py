"""pgdorm: 100%-PostgreSQL (18+) Python ORM powered by Rust and PyO3."""

from pgdorm._pgdorm import engine_version, min_postgres_version
from pgdorm.expr import Expr, Insert, OrderSpec, Select, insert, select
from pgdorm.pool import Pool
from pgdorm.table import Col, Int4, MaxLen, Numeric, Table, col, fk, identity, now, pk

__all__ = [
    "Col",
    "Expr",
    "Insert",
    "Int4",
    "MaxLen",
    "Numeric",
    "OrderSpec",
    "Pool",
    "Select",
    "Table",
    "col",
    "engine_version",
    "fk",
    "identity",
    "insert",
    "min_postgres_version",
    "now",
    "pk",
    "select",
]
__version__ = engine_version()

"""Query-layer exception classes (`JoinLintError`, `UnsafeDmlError`)."""

from pgdorm.model import PgdormError


class JoinLintError(PgdormError):
    """Raised when a JOIN violates FK resolution or index-coverage guardrails."""


class UnsafeDmlError(PgdormError):
    """Raised when an UPDATE/DELETE/MERGE lacks a WHERE predicate or targets a read-only table."""

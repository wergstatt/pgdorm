"""Core exception hierarchy for `pgdorm.migrate`."""


class MigrationError(RuntimeError):
    """Base error for all `pgdorm.migrate` planning, verification, and execution failures."""


class ChecksumMismatchError(MigrationError):
    """Raised when an applied migration's checksum diverges from the local definition."""


class HistoryDivergenceError(MigrationError):
    """Raised when migration version history is out of order, duplicated, or chain-broken."""


class MigrationLockError(MigrationError):
    """Raised when the migration advisory lock cannot be acquired."""

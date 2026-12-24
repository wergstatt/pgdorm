import pgdorm as pgd


class StageDeleteRows(pgd.Table, temp=pgd.enums.OnCommit.DELETE_ROWS):
    """Minimal local temp table for testing OnCommit.DELETE_ROWS rejection in transaction mode."""

    email: pgd.Col[str] = pgd.col()

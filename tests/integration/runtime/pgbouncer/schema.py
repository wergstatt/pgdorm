import pgdorm as pg


class StageDeleteRows(pg.Table, temp=pg.enums.OnCommit.DELETE_ROWS):
    """Minimal local temp table for testing OnCommit.DELETE_ROWS rejection in transaction mode."""

    email: pg.Col[str] = pg.col()

import pgdorm as pg


class StageDeleteRows(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DELETE_ROWS):
    """Minimal local temp table for testing OnCommit.DELETE_ROWS rejection in transaction mode."""

    email: pg.Col[str] = pg.col()


class TenantItem(pg.Table, schema="public"):
    """Unqualified public table for multi-schema search_path resolution test."""

    tenant_item_id: pg.Col[int] = pg.pk(default=pg.identity())
    code: pg.Col[str] = pg.col(unique=True)


class SharedCatalog(pg.Table, schema="public"):
    """Unqualified public table for multi-schema search_path resolution test."""

    shared_catalog_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col()

from uuid import UUID

import pgdorm as pg


class CloudTenant(pg.Table, schema="public"):
    cloud_tenant_id: pg.Col[UUID] = pg.pk(default=pg.uuidv7())
    slug: pg.Col[str] = pg.col(unique=True)
    plan: pg.Col[str] = pg.col()
    credits: pg.Col[int] = pg.col(default=0)


class CloudEventStage(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    slug: pg.Col[str] = pg.col()
    plan: pg.Col[str] = pg.col()
    credits: pg.Col[int] = pg.col()

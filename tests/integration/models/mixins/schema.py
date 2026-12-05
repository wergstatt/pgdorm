from datetime import datetime
from typing import Any

import pgdorm as pg
from pgdorm import Col


class TenantScoped(pg.Table, abstract=True):
    tenant_id: Col[int] = pg.col()


class Timestamped(pg.Table, abstract=True):
    created_at: Col[datetime] = pg.col(default=pg.now())


class Article(TenantScoped, Timestamped, schema="public"):
    article_id: Col[int] = pg.pk(default=pg.identity())
    title: Col[str] = pg.col()
    meta: Col[pg.Jsonb[dict[str, Any]]] = pg.col()
    # PG 18 VIRTUAL generated column projecting a JSONB key with zero storage!
    region: Col[str | None] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.region, cls.meta.json_text("region")),)

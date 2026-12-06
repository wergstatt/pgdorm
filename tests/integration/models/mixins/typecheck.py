from datetime import UTC, datetime
from typing import Any, assert_type

import pgdorm as pg
from pgdorm import typing as pgt
from tests.integration.models.mixins.schema import Article


def verify_mixin_types() -> None:
    assert_type(Article.tenant_id, pg.Col[int])
    assert_type(Article.created_at, pg.Col[datetime])
    assert_type(Article.article_id, pg.Col[int])

    a = Article(tenant_id=1, title="Hi", meta={"k": "v"})
    assert_type(a.tenant_id, int)
    assert_type(a.created_at, datetime)
    assert_type(a.meta, dict[str, Any])
    assert_type(a.region, str | None)

    a_with_ts = Article(tenant_id=1, created_at=datetime.now(UTC), title="Hi", meta={"k": "v"})
    assert_type(a_with_ts.created_at, datetime)

    q_article = (
        pg.select(Article)
        .where((Article.tenant_id == 1) & (Article.created_at <= datetime.now(UTC)))
        .order_by(Article.created_at.desc())
    )
    assert_type(q_article, pgt.Select[Article])

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, assert_type

import pgdorm as pg
from tests.models.grid.schema import Edge, Generator, PowerLine, Substation, Vertex
from tests.models.inheritance.schema import CardPayment, WirePayment
from tests.models.mixins.schema import Article
from tests.models.partitioning.schema import MetricEvent


def verify_model_types() -> None:
    # Mixin class-level Col[T] descriptors & instance fields (required + server-defaulted)
    assert_type(Article.tenant_id, pg.Col[int])
    assert_type(Article.created_at, pg.Col[datetime])
    assert_type(Article.article_id, pg.Col[int])

    a = Article(tenant_id=1, title="Hi", meta={"k": "v"})
    assert_type(a.tenant_id, int)
    assert_type(a.created_at, datetime)
    assert_type(a.meta, dict[str, Any])
    assert_type(a.region, str | None)

    # Explicit override of server-defaulted mixin column is accepted and typed
    a_with_ts = Article(tenant_id=1, created_at=datetime.now(UTC), title="Hi", meta={"k": "v"})
    assert_type(a_with_ts.created_at, datetime)

    q_article = (
        pg.select(Article)
        .where((Article.tenant_id == 1) & (Article.created_at <= datetime.now(UTC)))
        .order_by(Article.created_at.desc())
    )
    assert_type(q_article, pg.Select[Article])

    c = CardPayment(amount=Decimal("10.00"), card_last4="4242")
    assert_type(c.card_last4, str)
    w = WirePayment(amount=Decimal("20.00"), iban="DE123")
    assert_type(w.iban, str)

    ev = MetricEvent(occurred_at=datetime.now(UTC), service="api", latency_ms=5)
    assert_type(ev.latency_ms, int)

    # Class-Table Inheritance (CTI): full IDE / static type-checker autocomplete for parent cols!
    assert_type(Substation.vertex_id, pg.Col[int])
    assert_type(Substation.code, pg.Col[str])
    assert_type(Substation.bay_count, pg.Col[int])

    sub = Substation(code="SUB-1", nominal_kv=380, bay_count=8)
    parent_ref: Vertex = sub
    assert_type(parent_ref.vertex_id, int)
    assert_type(sub.vertex_id, int)
    assert_type(sub.code, str)
    assert_type(sub.bay_count, int)

    line = PowerLine(
        from_vertex_id=1,
        to_vertex_id=2,
        name="L-1",
        length_km=Decimal("12.50"),
        max_amps=1200,
    )
    edge_ref: Edge = line
    assert_type(edge_ref.edge_id, int)
    assert_type(line.from_vertex_id, int)
    assert_type(line.length_km, Decimal)

    q_sub = pg.select(Substation).where(Substation.nominal_kv >= 220)
    assert_type(q_sub, pg.Select[Substation])

    q_promote = pg.insert_subtype(
        Generator, vertex_id=1, rated_mw=Decimal("100.00"), fuel_type="solar"
    ).returning(Generator)
    assert_type(q_promote, pg.InsertSubtype[Generator, Generator])

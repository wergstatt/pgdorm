from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, assert_type

from tests.models.inheritance.schema import CardPayment, WirePayment
from tests.models.mixins.schema import Article
from tests.models.partitioning.schema import MetricEvent


def verify_model_types() -> None:
    a = Article(tenant_id=1, title="Hi", meta={"k": "v"})
    assert_type(a.tenant_id, int)
    assert_type(a.created_at, datetime)
    assert_type(a.meta, dict[str, Any])
    assert_type(a.region, str | None)

    c = CardPayment(amount=Decimal("10.00"), card_last4="4242")
    assert_type(c.card_last4, str)
    w = WirePayment(amount=Decimal("20.00"), iban="DE123")
    assert_type(w.iban, str)

    ev = MetricEvent(occurred_at=datetime.now(UTC), service="api", latency_ms=5)
    assert_type(ev.latency_ms, int)

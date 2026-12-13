import inspect

import pytest

import pgdorm as pg
import pgdorm.typing as pgt

pytestmark = pytest.mark.unit


def test_advisory_xact_lock_surface_and_signatures() -> None:
    assert hasattr(pg.Transaction, "advisory_xact_lock")
    assert hasattr(pg.Transaction, "try_advisory_xact_lock")
    assert not hasattr(pgt.ReadTransaction, "advisory_xact_lock")
    assert not hasattr(pgt.ReadTransaction, "try_advisory_xact_lock")

    for method in (pg.Transaction.advisory_xact_lock, pg.Transaction.try_advisory_xact_lock):
        sig = inspect.signature(method)
        assert list(sig.parameters) == ["self", "key", "shared"]
        assert sig.parameters["shared"].kind is inspect.Parameter.KEYWORD_ONLY
        assert sig.parameters["shared"].default is False

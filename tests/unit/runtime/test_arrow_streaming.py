import inspect

import pytest

import pgdorm as pg
import pgdorm.typing as pgt

pytestmark = pytest.mark.unit


def test_stage_arrow_and_stream_copy_to_arrow_surface() -> None:
    # tx.stage_arrow lives ONLY on Transaction (never Pipeline, ReadTransaction, Pool, or ReadPool)
    assert hasattr(pg.Transaction, "stage_arrow")
    assert not hasattr(pgt.Pipeline, "stage_arrow")
    assert not hasattr(pgt.ReadTransaction, "stage_arrow")
    assert not hasattr(pg.Pool, "stage_arrow")
    assert not hasattr(pgt.ReadPool, "stage_arrow")

    sig = inspect.signature(pg.Transaction.stage_arrow)
    assert list(sig.parameters) == ["self", "table", "source", "columns", "index_on", "analyze"]
    assert sig.parameters["columns"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["columns"].default is None
    assert sig.parameters["index_on"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["index_on"].default == ()
    assert sig.parameters["analyze"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["analyze"].default is True

    # stream_copy_to_arrow lives on all read/write pools and transactions
    for cls in (pg.Pool, pgt.ReadPool, pg.Transaction, pgt.ReadTransaction):
        assert hasattr(cls, "stream_copy_to_arrow")
        s_sig = inspect.signature(cls.stream_copy_to_arrow)
        assert list(s_sig.parameters) == ["self", "source", "batch_size"]
        assert s_sig.parameters["batch_size"].kind is inspect.Parameter.KEYWORD_ONLY
        assert s_sig.parameters["batch_size"].default == 65_536

import inspect

import pytest

import pgdorm as pg
import pgdorm.typing as pgt


@pytest.mark.unit
def test_database_ddl_is_pool_only_with_expected_signatures() -> None:
    assert hasattr(pg.Pool, "create_database")
    assert hasattr(pg.Pool, "drop_database")
    assert not hasattr(pgt.ReadPool, "create_database")
    assert not hasattr(pgt.ReadPool, "drop_database")
    assert not hasattr(pg.Transaction, "create_database")
    assert not hasattr(pg.Transaction, "drop_database")

    create_sig = inspect.signature(pg.Pool.create_database)
    assert list(create_sig.parameters) == ["self", "name", "template"]
    assert create_sig.parameters["template"].kind is inspect.Parameter.KEYWORD_ONLY
    assert create_sig.parameters["template"].default is None

    drop_sig = inspect.signature(pg.Pool.drop_database)
    assert list(drop_sig.parameters) == ["self", "name", "if_exists", "force"]
    assert drop_sig.parameters["if_exists"].kind is inspect.Parameter.KEYWORD_ONLY
    assert drop_sig.parameters["if_exists"].default is True
    assert drop_sig.parameters["force"].kind is inspect.Parameter.KEYWORD_ONLY
    assert drop_sig.parameters["force"].default is False

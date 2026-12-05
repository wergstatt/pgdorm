from archmap.local_tables import count_local_tables


def test_counts_tables_subtypes_and_local_bases() -> None:
    src = """
import pgdorm as pg
from tests.test_support.dorm import Task

class Wing(pg.Table):
    wing_id: pg.Col[int] = pg.pk()

class Annex(Wing, joined=True):
    pass

class Kind(pg.TypeTable):
    A = 1

class Chore(Task, joined=True):
    pass

class RowShape:
    wing_id: int
"""
    assert count_local_tables(src) == 4


def test_negative_schema_rule_tests_inside_raises_do_not_count() -> None:
    src = """
import types
import pytest
import pgdorm as pg

def test_bad() -> None:
    with pytest.raises(pg.SchemaLintError):
        class Bad(pg.Table):
            x: pg.Col[int]
    with pytest.raises(pg.SchemaLintError):
        types.new_class("AlsoBad", (pg.Table,))

def test_built() -> None:
    types.new_class("Built", (pg.Table,))
    type("Typed", (pg.Table,), {})
"""
    assert count_local_tables(src) == 2


def test_async_with_raises_also_marks_negatives() -> None:
    src = """
import pytest
import pgdorm as pg

async def test_bad() -> None:
    async with ctx():
        class Counted(pg.Table):
            pass
    with pytest.raises(ValueError), other():
        class Negative(pg.Table):
            pass
"""
    assert count_local_tables(src) == 1

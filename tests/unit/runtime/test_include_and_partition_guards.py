"""Unit tests for strict include() column type guards and partition verification helpers."""

import importlib
from dataclasses import dataclass

import pytest

from pgdorm.query._internal import NestedIncludeSlot, NestedIntoPlan, NestedIntoTarget

_rp = importlib.import_module("pgdorm.runtime._primitives._row_program")

pytestmark = pytest.mark.unit


@dataclass(frozen=True, slots=True)
class _ChildRow:
    ci: str


@dataclass(frozen=True, slots=True)
class _ParentRow:
    items: list[_ChildRow]


@dataclass(frozen=True, slots=True)
class _ParentScalars:
    items: list[str]


def test_include_rejects_unexpected_non_list_wire_values_with_column_name() -> None:
    """Only `None` means no rows; non-list wire values raise `TypeError` naming the column."""
    multi_inc = NestedIncludeSlot(
        field_name="items",
        alias="items",
        elem_cls=_ChildRow,
        col_indices=(0,),
        col_names=("ci",),
    )
    multi_plan = NestedIntoPlan(
        model_cls=_ParentRow,
        is_table=False,
        optional=False,
        presence_indices=(),
        scalars=(),
        children=(),
        includes=(multi_inc,),
    )
    make_multi = _rp.row_maker(NestedIntoTarget(plan=multi_plan), (), width=1)
    assert make_multi((None,)) == _ParentRow(items=[])
    assert make_multi((["Ab", "cd"],)) == _ParentRow(items=[_ChildRow("Ab"), _ChildRow("cd")])
    for bad in (b"", b"\x00\x01", "{Ab,cd}", 42):
        with pytest.raises(TypeError, match=r"include\(\) column 'items\.ci'"):
            make_multi((bad,))

    scalar_inc = NestedIncludeSlot(
        field_name="items",
        alias="items",
        elem_cls=object,
        col_indices=(0,),
        col_names=(),
    )
    scalar_plan = NestedIntoPlan(
        model_cls=_ParentScalars,
        is_table=False,
        optional=False,
        presence_indices=(),
        scalars=(),
        children=(),
        includes=(scalar_inc,),
    )
    make_scalar = _rp.row_maker(NestedIntoTarget(plan=scalar_plan), (), width=1)
    assert make_scalar((None,)) == _ParentScalars(items=[])
    assert make_scalar((["Ab"],)) == _ParentScalars(items=["Ab"])
    for bad in (b"", b"\x01", "{Ab}"):
        with pytest.raises(TypeError, match=r"include\(\) column 'items'"):
            make_scalar((bad,))

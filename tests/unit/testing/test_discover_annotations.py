"""Unit tests ensuring `discover_queries` matches only exact query return annotations."""

import types
from typing import Never

import pytest

import pgdorm as pgd
from pgdorm.testing import discover_queries

pytestmark = pytest.mark.unit


class SelectedItem:
    pass


class UpdatePayload:
    pass


class DeleteResult:
    pass


def test_discover_queries_skips_substring_and_container_annotations() -> None:
    called: list[str] = []
    mod = types.ModuleType("discover_annotation_guard_sample")

    def build_selected() -> SelectedItem:
        called.append("build_selected")
        return SelectedItem()

    def build_update() -> UpdatePayload:
        called.append("build_update")
        return UpdatePayload()

    def build_delete() -> DeleteResult:
        called.append("build_delete")
        return DeleteResult()

    def build_list() -> list[SelectedItem]:
        called.append("build_list")
        return []

    def build_union() -> SelectedItem | None:
        called.append("build_union")
        return None

    def bad_syntax() -> Never:
        called.append("bad_syntax")
        raise AssertionError

    bad_syntax.__annotations__ = {"return": "Select["}

    def list_of_query() -> object:
        called.append("list_of_query")
        return object()

    list_of_query.__annotations__ = {"return": "list[Select[object]]"}

    def non_str() -> object:
        called.append("non_str")
        return object()

    non_str.__annotations__ = {"return": 123}

    for fn in (
        build_selected,
        build_update,
        build_delete,
        build_list,
        build_union,
        bad_syntax,
        list_of_query,
        non_str,
    ):
        fn.__module__ = mod.__name__
        setattr(mod, fn.__name__, fn)

    assert discover_queries(mod) == ()
    assert called == []


def test_discover_queries_accepts_qualified_and_bare_annotations() -> None:
    sample_select = pgd.select_expr(pgd.lit(1))
    sample_prepared = pgd.prepare(sample_select)
    mod = types.ModuleType("discover_annotation_accept_sample")

    def attr_sub() -> object:
        return sample_select

    attr_sub.__annotations__ = {"return": "pg.Select[object]"}

    def bare_name() -> object:
        return sample_prepared

    bare_name.__annotations__ = {"return": "PreparedQuery"}

    for fn in (attr_sub, bare_name):
        fn.__module__ = mod.__name__
        setattr(mod, fn.__name__, fn)

    assert discover_queries(mod) == (sample_select, sample_prepared)


def test_discover_queries_resolves_pep649_forwardref_when_value_eval_fails() -> None:
    sample_select = pgd.select_expr(pgd.lit(7))
    mod = types.ModuleType("discover_pep649_forwardref_sample")

    def deferred_builder() -> object:
        return sample_select

    def _pep649_annotate(fmt: int) -> dict[str, object]:
        if fmt == 1:
            raise NameError("UnimportedModel is not defined")
        return {"return": "Select[UnimportedModel]"}

    deferred_builder.__annotate__ = _pep649_annotate
    deferred_builder.__module__ = mod.__name__
    mod.__dict__["deferred_builder"] = deferred_builder

    assert discover_queries(mod) == (sample_select,)

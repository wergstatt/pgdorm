"""Unit tests ensuring `discover_queries` matches only exact query return annotations."""

import types
from typing import Never

import pytest

from pgdorm.testing import discover_queries
from pgdorm.testing._discover import _has_query_return_annotation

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

    for fn in (build_selected, build_update, build_delete, build_list, build_union):
        fn.__module__ = mod.__name__
        setattr(mod, fn.__name__, fn)

    assert discover_queries(mod) == ()
    assert called == []


def test_has_query_return_annotation_exact_forms() -> None:
    def plain() -> object:
        return object()

    def bad_syntax() -> Never:
        raise AssertionError

    bad_syntax.__annotations__ = {"return": "Select["}

    def attr_sub() -> object:
        return object()

    attr_sub.__annotations__ = {"return": "pg.Select[object]"}

    def bare_name() -> object:
        return object()

    bare_name.__annotations__ = {"return": "PreparedQuery"}

    def list_of_query() -> object:
        return object()

    list_of_query.__annotations__ = {"return": "list[Select[object]]"}

    def non_str() -> object:
        return object()

    non_str.__annotations__ = {"return": 123}

    assert not _has_query_return_annotation(plain)
    assert not _has_query_return_annotation(bad_syntax)
    assert not _has_query_return_annotation(list_of_query)
    assert not _has_query_return_annotation(non_str)
    assert _has_query_return_annotation(attr_sub)
    assert _has_query_return_annotation(bare_name)

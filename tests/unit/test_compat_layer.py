"""Unit tests for the zero-dependency Python 3.14+ compatibility layer."""

import builtins
import importlib
import typing
from collections.abc import Callable, Mapping
from types import MappingProxyType, ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.unit


def _load_pkg_compat() -> ModuleType:
    return importlib.import_module("pgdorm._compat")


def _load_tools_compat() -> ModuleType:
    return importlib.import_module("_compat")


def _attr(obj: object, name: str) -> Any:
    return getattr(obj, name)


@pytest.mark.parametrize("loader", [_load_pkg_compat, _load_tools_compat], ids=["pgdorm", "tools"])
def test_frozendict_fallback_constructors_and_mapping_protocol(
    loader: Callable[[], ModuleType],
) -> None:
    mod = loader()
    fallback_cls = _attr(mod, "_FrozenDictFallback")

    empty = fallback_cls()
    assert len(empty) == 0
    assert list(empty) == []
    assert repr(empty) == "frozendict()"
    assert not hasattr(empty, "__dict__")

    src = {"a": 1, "b": 2}
    from_map = fallback_cls(src)
    src["c"] = 3
    assert len(from_map) == 2
    assert from_map["a"] == 1
    assert "b" in from_map
    assert "c" not in from_map
    assert list(from_map) == ["a", "b"]
    assert list(reversed(from_map)) == ["b", "a"]
    assert repr(from_map) == "frozendict({'a': 1, 'b': 2})"

    from_pairs = fallback_cls([("x", 10), ("y", 20)])
    assert from_pairs == {"x": 10, "y": 20}

    from_kwargs = fallback_cls(k1="v1", k2="v2")
    assert from_kwargs == {"k1": "v1", "k2": "v2"}

    from_map_and_kwargs = fallback_cls({"a": 1}, b=2)
    assert from_map_and_kwargs == {"a": 1, "b": 2}

    from_pairs_and_kwargs = fallback_cls([("a", 1)], b=2)
    assert from_pairs_and_kwargs == {"a": 1, "b": 2}

    from_keys_default = fallback_cls.fromkeys(["a", "b"])
    assert from_keys_default == {"a": None, "b": None}

    from_keys_val = fallback_cls.fromkeys(("a", "b"), 7)
    assert from_keys_val == {"a": 7, "b": 7}

    assert from_map.copy() is from_map
    assert isinstance(from_map, Mapping)
    assert typing.get_origin(fallback_cls[str, int]) is fallback_cls
    assert typing.get_args(fallback_cls[str, int]) == (str, int)

    with pytest.raises(TypeError):
        fallback_cls(1, 2)


@pytest.mark.parametrize("loader", [_load_pkg_compat, _load_tools_compat], ids=["pgdorm", "tools"])
def test_frozendict_fallback_equality_hashing_and_union_operators(
    loader: Callable[[], ModuleType],
) -> None:
    mod = loader()
    fallback_cls = _attr(mod, "_FrozenDictFallback")

    fd1 = fallback_cls(a=1, b=2)
    fd2 = fallback_cls([("b", 2), ("a", 1)])
    fd3 = fallback_cls(a=1, b=3)

    assert fd1 == fd2
    assert fd1 != fd3
    assert fd1 == {"a": 1, "b": 2}
    assert fd1 == MappingProxyType({"a": 1, "b": 2})
    assert (fd1 == [("a", 1), ("b", 2)]) is False
    assert fd1.__eq__(123) is NotImplemented

    h1 = hash(fd1)
    assert hash(fd1) == h1
    assert hash(fd2) == h1
    assert {fd1: "ok"}[fd2] == "ok"

    unhashable = fallback_cls(items=[1, 2])
    with pytest.raises(TypeError, match="unhashable"):
        hash(unhashable)

    merged_map = fd1 | {"b": 20, "c": 3}
    assert isinstance(merged_map, fallback_cls)
    assert merged_map == {"a": 1, "b": 20, "c": 3}

    merged_fd = fd1 | fallback_cls(c=3)
    assert isinstance(merged_fd, fallback_cls)
    assert merged_fd == {"a": 1, "b": 2, "c": 3}

    assert fd1.__or__(42) is NotImplemented
    with pytest.raises(TypeError):
        _ = fd1 | 42

    rmerged_dict = {"a": 99, "z": 0} | fd1
    assert type(rmerged_dict) is dict
    assert rmerged_dict == {"a": 1, "b": 2, "z": 0}

    rmerged_proxy = MappingProxyType({"z": 0}) | fd1
    assert type(rmerged_proxy) is dict
    assert rmerged_proxy == {"z": 0, "a": 1, "b": 2}

    rmerged_fd = fd1.__ror__(fallback_cls(a=99, z=0))
    assert isinstance(rmerged_fd, fallback_cls)
    assert rmerged_fd == {"a": 1, "b": 2, "z": 0}

    assert fd1.__ror__(42) is NotImplemented
    with pytest.raises(TypeError):
        _ = 42 | fd1


def test_runtime_typeform_disjoint_base_and_exported_bindings() -> None:
    mod = _load_pkg_compat()
    runtime_tf = _attr(mod, "_RuntimeTypeForm")()
    assert runtime_tf[int] is int
    assert runtime_tf[str | None] == (str | None)

    identity_db = _attr(mod, "_identity_disjoint_base")

    class _Sample:
        pass

    assert identity_db(_Sample) is _Sample

    exported_fd = _attr(mod, "frozendict")
    exported_tf = _attr(mod, "TypeForm")
    exported_db = _attr(mod, "disjoint_base")

    tools_mod = _load_tools_compat()
    tools_fd = _attr(tools_mod, "frozendict")
    if hasattr(builtins, "frozendict"):
        assert exported_fd is _attr(builtins, "frozendict")
        assert tools_fd is _attr(builtins, "frozendict")
        assert exported_tf is _attr(typing, "TypeForm")
        assert exported_db is _attr(typing, "disjoint_base")
    else:
        assert exported_fd is _attr(mod, "_FrozenDictFallback")
        assert tools_fd is _attr(tools_mod, "_FrozenDictFallback")
        assert isinstance(exported_tf, _attr(mod, "_RuntimeTypeForm"))
        assert exported_db is identity_db

    assert exported_fd(a=1) == {"a": 1}
    assert tools_fd(a=1) == exported_fd(a=1)

"""Zero-dependency Python 3.14+ compatibility layer for PEP 814/747/800 primitives."""

import builtins
import typing
from collections.abc import Iterable, Iterator, Mapping
from typing import Protocol, Self, cast, overload, runtime_checkable


@runtime_checkable
class NamedTupleProto(Protocol):
    """Structural protocol for `NamedTuple` classes exposing `_fields`."""

    _fields: tuple[str, ...]


@runtime_checkable
class HasModelFieldsProto(Protocol):
    """Structural protocol for model classes exposing `model_fields`."""

    model_fields: Mapping[str, object]


class _FrozenDictFallback[K, V](Mapping[K, V]):
    __slots__ = ("_d", "_h")

    @overload
    def __init__(self, /) -> None: ...

    @overload
    def __init__(
        self,
        data: Mapping[K, V] | Iterable[tuple[K, V]],
        /,
    ) -> None: ...

    @overload
    def __init__[V2](
        self: _FrozenDictFallback[str, V2],
        /,
        **kwargs: V2,
    ) -> None: ...

    @overload
    def __init__[V2](
        self: _FrozenDictFallback[str, V2],
        data: Mapping[str, V2] | Iterable[tuple[str, V2]],
        /,
        **kwargs: V2,
    ) -> None: ...

    def __init__(
        self,
        data: (
            Mapping[K, V]
            | Iterable[tuple[K, V]]
            | Mapping[str, object]
            | Iterable[tuple[str, object]]
        ) = (),
        /,
        **kwargs: object,
    ) -> None:
        raw: dict[object, object] = dict(data.items()) if isinstance(data, Mapping) else dict(data)
        if kwargs:
            raw.update(kwargs)
        # typing-boundary: overloaded __init__ constrains entries to (K, V)
        self._d: dict[K, V] = cast("dict[K, V]", raw)
        self._h: int | None = None

    def __getitem__(self, key: K, /) -> V:
        return self._d[key]

    def __iter__(self) -> Iterator[K]:
        return iter(self._d)

    def __reversed__(self) -> Iterator[K]:
        return reversed(self._d)

    def __len__(self) -> int:
        return len(self._d)

    def __contains__(self, key: object, /) -> bool:
        return key in self._d

    def __eq__(self, other: object, /) -> bool:
        if isinstance(other, _FrozenDictFallback):
            return self._d == other._d
        if isinstance(other, Mapping):
            return self._d == other
        return NotImplemented

    def __hash__(self) -> int:
        cached = self._h
        if cached is None:
            cached = hash(frozenset(self._d.items()))
            self._h = cached
        return cached

    def __or__(self, other: object, /) -> _FrozenDictFallback[object, object]:
        if isinstance(other, Mapping):
            return _FrozenDictFallback({**self._d, **other})
        return NotImplemented

    def __ror__(
        self, other: object, /
    ) -> dict[object, object] | _FrozenDictFallback[object, object]:
        if isinstance(other, _FrozenDictFallback):
            return _FrozenDictFallback({**other._d, **self._d})
        if isinstance(other, Mapping):
            return {**other, **self._d}
        return NotImplemented

    def copy(self) -> Self:
        return self

    @staticmethod
    def fromkeys[K2, V2](
        iterable: Iterable[K2],
        value: V2 | None = None,
        /,
    ) -> _FrozenDictFallback[K2, V2 | None]:
        return _FrozenDictFallback(dict.fromkeys(iterable, value))

    def __repr__(self) -> str:
        return f"frozendict({self._d!r})" if self._d else "frozendict()"


class _RuntimeTypeForm:
    __slots__ = ()

    def __getitem__(self, item: object, /) -> object:
        return item


def _identity_disjoint_base[T](cls: T, /) -> T:
    return cls


frozendict = getattr(builtins, "frozendict", _FrozenDictFallback)
TypeForm = getattr(typing, "TypeForm", _RuntimeTypeForm())
disjoint_base = getattr(typing, "disjoint_base", _identity_disjoint_base)

__all__ = [
    "HasModelFieldsProto",
    "NamedTupleProto",
    "TypeForm",
    "disjoint_base",
    "frozendict",
]

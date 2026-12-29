import sys
from collections.abc import Iterable, Iterator, Mapping
from typing import Protocol, Self, overload, runtime_checkable

@runtime_checkable
class NamedTupleProto(Protocol):
    _fields: tuple[str, ...]

@runtime_checkable
class HasModelFieldsProto(Protocol):
    model_fields: Mapping[str, object]

if sys.version_info >= (3, 15):
    from builtins import frozendict as frozendict
    from typing import TypeForm as TypeForm
    from typing import disjoint_base as disjoint_base
else:
    from typing_extensions import TypeForm as TypeForm
    from typing_extensions import disjoint_base as disjoint_base

    class frozendict[K, V](Mapping[K, V]):  # noqa: N801
        @overload
        def __new__[K2, V2](cls) -> frozendict[K2, V2]: ...
        @overload
        def __new__[K2, V2](
            cls, data: Mapping[K2, V2] | Iterable[tuple[K2, V2]], /
        ) -> frozendict[K2, V2]: ...
        @overload
        def __new__[V2](cls, **kwargs: V2) -> frozendict[str, V2]: ...
        @overload
        def __new__[V2](
            cls, data: Mapping[str, V2] | Iterable[tuple[str, V2]], /, **kwargs: V2
        ) -> frozendict[str, V2]: ...
        def __getitem__(self, key: K, /) -> V: ...
        def __iter__(self) -> Iterator[K]: ...
        def __reversed__(self) -> Iterator[K]: ...
        def __len__(self) -> int: ...
        def __contains__(self, key: object, /) -> bool: ...
        def __eq__(self, other: object, /) -> bool: ...
        def __hash__(self) -> int: ...
        def __or__[K2, V2](self, other: Mapping[K2, V2], /) -> frozendict[K | K2, V | V2]: ...
        @overload
        def __ror__[K2, V2](self, other: frozendict[K2, V2], /) -> frozendict[K | K2, V | V2]: ...
        @overload
        def __ror__[K2, V2](self, other: dict[K2, V2], /) -> dict[K | K2, V | V2]: ...
        @overload
        def __ror__[K2, V2](self, other: Mapping[K2, V2], /) -> Mapping[K | K2, V | V2]: ...
        def copy(self) -> Self: ...
        @overload
        @staticmethod
        def fromkeys[K2](iterable: Iterable[K2], /) -> frozendict[K2, None]: ...
        @overload
        @staticmethod
        def fromkeys[K2, V2](iterable: Iterable[K2], value: V2, /) -> frozendict[K2, V2]: ...

__all__ = [
    "HasModelFieldsProto",
    "NamedTupleProto",
    "TypeForm",
    "disjoint_base",
    "frozendict",
]

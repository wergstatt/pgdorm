"""Typed JSONB column resolution (`pg.jsonb()`) and lazy Pydantic v2 adapter."""

import dataclasses
import importlib
import types
from collections.abc import Callable, Mapping
from typing import Protocol, Union, get_args, get_origin

from pgdorm._compat import frozendict
from pgdorm.model._expr import (
    UNSET,
    ResolvedType,
    SchemaLintError,
    ServerDefault,
    TypeDecorator,
    _FieldSpec,
    unwrap_type_aliases,
    validate_comment,
)
from pgdorm.model._fields._jsonb_dc import _DataclassJsonbAdapter, strip_ann
from pgdorm.model._fields._specifiers import _FieldReturn

_UNTYPED_BAG_TYPES = (
    dict,
    Mapping,
    frozendict,
    list,
    tuple,
    set,
    frozenset,
    int,
    str,
    float,
    bool,
    bytes,
    object,
)


class _TypeAdapterProto(Protocol):
    def validate_python(self, data: object) -> object: ...
    def validate_json(self, data: str | bytes) -> object: ...
    def dump_python(self, instance: object, *, mode: str = ...) -> object: ...


class _PydanticModProto(Protocol):
    def TypeAdapter(self, type_: object) -> _TypeAdapterProto: ...  # noqa: N802


def _default_pydantic_loader() -> _PydanticModProto | None:
    try:
        mod: object = importlib.import_module("pydantic")
    except ImportError:
        return None
    else:
        return mod  # ty: ignore[invalid-explicit-return]


def _is_pydantic_base_model_subclass(tp: object) -> bool:
    if not isinstance(tp, type):
        return False
    return any(
        base.__name__ == "BaseModel" and base.__module__.startswith("pydantic")
        for base in tp.__mro__[1:]
    )


def _is_pydantic_root_model(tp: object) -> bool:
    if not isinstance(tp, type):
        return False
    return any(
        base.__name__ == "RootModel" and base.__module__.startswith("pydantic")
        for base in tp.__mro__
    )


def _extract_jsonb_arms(raw: object) -> tuple[list[object], bool]:
    cur = strip_ann(raw)
    origin = get_origin(cur)
    if origin is Union or origin is types.UnionType:
        arms: list[object] = []
        nullable = False
        for a in get_args(cur):
            sub_arms, sub_null = _extract_jsonb_arms(a)
            arms.extend(sub_arms)
            nullable = nullable or sub_null
        return arms, nullable
    if cur is type(None):
        return [], True
    return [cur], False


def _is_valid_jsonb_arm(arm: object) -> bool:
    if type(arm).__name__ == "_AnyMeta" or arm in _UNTYPED_BAG_TYPES or get_origin(arm) is not None:
        return False
    if not isinstance(arm, type):
        return False
    if arm.__name__ == "BaseModel" and arm.__module__.startswith("pydantic"):
        return False
    if _is_pydantic_root_model(arm):
        return False
    return dataclasses.is_dataclass(arm) or _is_pydantic_base_model_subclass(arm)


def _strip_none_from_target(raw: object) -> object:
    cur = strip_ann(raw)
    origin = get_origin(cur)
    if origin is Union or origin is types.UnionType:
        rest = [a for a in get_args(cur) if a is not type(None)]
        if len(rest) == 1:
            return rest[0]
        acc = rest[0]
        for nxt in rest[1:]:
            acc = acc | nxt
        return acc
    return raw


class _PydanticJsonbAdapter(TypeDecorator[object, object]):
    """Pydantic v2 `TypeAdapter`-backed JSONB bind/result adapter (loaded lazily)."""

    impl = "jsonb"

    def __init__(self, target_type: object, pydantic_mod: _PydanticModProto) -> None:
        self._target = target_type
        self._adapter = pydantic_mod.TypeAdapter(target_type)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _PydanticJsonbAdapter) and self._target == other._target

    def __hash__(self) -> int:
        return hash((_PydanticJsonbAdapter, self._target))

    def validate_value(self, value: object) -> object:
        return self._adapter.validate_python(value)

    def process_bind_param(self, value: object) -> object:
        validated = self._adapter.validate_python(value)
        return self._adapter.dump_python(validated, mode="json")

    def process_result_value(self, value: object) -> object:
        if isinstance(value, (str, bytes)):
            return self._adapter.validate_json(value)
        return self._adapter.validate_python(value)


def _build_jsonb_adapter(
    raw: object,
    arms: list[object],
    *,
    nullable: bool,
    pydantic_mod: _PydanticModProto | None,
) -> _PydanticJsonbAdapter | _DataclassJsonbAdapter:
    if pydantic_mod is not None:
        inner_target = _strip_none_from_target(raw) if nullable else raw
        return _PydanticJsonbAdapter(inner_target, pydantic_mod)
    if len(arms) == 1 and dataclasses.is_dataclass(arms[0]) and isinstance(arms[0], type):
        return _DataclassJsonbAdapter(arms[0])
    raise ImportError(
        "Typed JSONB with BaseModel or union types requires pydantic: "
        "pip install 'pgdorm[pydantic]'"
    )


def resolve_jsonb_type(
    ann: object,
    *,
    col_origin: object = None,
    _pydantic_loader: Callable[[], _PydanticModProto | None] | None = None,
) -> ResolvedType:
    """Validate and resolve a typed `pg.jsonb()` annotation (dataclass, BaseModel, or union)."""
    raw = unwrap_type_aliases(ann)
    if col_origin is not None and get_origin(raw) is col_origin:
        raw = unwrap_type_aliases(get_args(raw)[0])
    arms, nullable = _extract_jsonb_arms(raw)
    if not arms or any(not _is_valid_jsonb_arm(a) for a in arms):
        raise SchemaLintError(
            f"Untyped JSONB bags are forbidden in pg.jsonb(): got {ann!r}. "
            "Pass a typed Pydantic BaseModel, @dataclass, or union of them."
        )
    loader = _pydantic_loader if _pydantic_loader is not None else _default_pydantic_loader
    adapter = _build_jsonb_adapter(raw, arms, nullable=nullable, pydantic_mod=loader())
    return ResolvedType(
        pg_type="jsonb",
        py_type=arms[0] if len(arms) == 1 else raw,
        nullable=nullable,
        type_decorator=adapter,
    )


def jsonb(
    *,
    default: object = UNSET,
    default_factory: Callable[[], object] | None = None,
    index: bool = False,
    immutable: bool = False,
    secret: bool = False,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    if (
        isinstance(default, ServerDefault)
        and default.client_factory is not None
        and default_factory is not None
    ):
        raise SchemaLintError(
            "Cannot combine ServerDefault(client_factory=...) with default_factory=..."
        )
    return _FieldSpec(
        default=default,
        default_factory=default_factory,
        index=index,
        immutable=immutable,
        secret=secret,
        comment=comment,
        is_jsonb=True,
    )


__all__ = [
    "_DataclassJsonbAdapter",
    "_PydanticJsonbAdapter",
    "jsonb",
    "resolve_jsonb_type",
]

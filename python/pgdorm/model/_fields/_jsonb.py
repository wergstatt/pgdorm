"""Typed JSONB column resolution (`pg.jsonb()`) backed by Pydantic v2 `TypeAdapter`."""

import dataclasses
import operator
import sys
import types
from collections.abc import Callable, Mapping
from typing import Annotated, Protocol, Union, get_args, get_origin, is_typeddict, runtime_checkable

from pgdorm._compat import frozendict
from pgdorm.model._expr import (
    UNSET,
    EncodedJsonBytes,
    ResolvedType,
    SchemaLintError,
    ServerDefault,
    TypeDecorator,
    _FieldSpec,
    unwrap_type_aliases,
    validate_comment,
)
from pgdorm.model._fields._specifiers import _FieldReturn, coerce_expr_default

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


def strip_ann(tp: object) -> object:
    cur = unwrap_type_aliases(tp)
    while get_origin(cur) is Annotated:
        cur = unwrap_type_aliases(get_args(cur)[0])
    return cur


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
    if "pydantic" in sys.modules or hasattr(arm, "__pydantic_fields__"):
        from pydantic import BaseModel, RootModel  # noqa: PLC0415

        if arm is BaseModel:
            return False
        if issubclass(arm, BaseModel):
            return not issubclass(arm, RootModel)
    return dataclasses.is_dataclass(arm) or is_typeddict(arm)


@runtime_checkable
class _SupportsBitOr(Protocol):
    def __or__(self, other: object, /) -> object: ...


def _strip_none_from_target(raw: object) -> object:
    unwrapped = unwrap_type_aliases(raw)
    origin = get_origin(unwrapped)
    if origin is Annotated:
        args = get_args(unwrapped)
        inner = _strip_none_from_target(args[0])
        return operator.getitem(Annotated, (inner, *args[1:]))
    if origin is Union or origin is types.UnionType:
        rest = [_strip_none_from_target(a) for a in get_args(unwrapped) if a is not type(None)]
        acc = rest[0]
        for nxt in rest[1:]:
            assert isinstance(acc, _SupportsBitOr)
            acc = acc | nxt
        return acc
    return raw


class _SchemaValidatorProto(Protocol):
    def validate_python(
        self,
        input: object,  # noqa: A002 — matches pydantic_core.SchemaValidator signature
        /,
        *,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> object: ...


class _TypeAdapterProto(Protocol):
    @property
    def validator(self) -> _SchemaValidatorProto: ...
    def validate_python(self, value: object, /) -> object: ...
    def validate_json(self, value: str | bytes | bytearray, /) -> object: ...
    def dump_json(
        self,
        value: object,
        /,
        *,
        fallback: Callable[[object], object] | None = None,
    ) -> bytes: ...


def build_type_adapter(
    target_type: object,
    *,
    config: Mapping[str, object] | None = None,
) -> _TypeAdapterProto:
    """Construct a `pydantic.TypeAdapter` from a runtime Python type annotation."""
    from pydantic import ConfigDict, TypeAdapter  # noqa: PLC0415

    eff_cfg = ConfigDict(**config) if config is not None else None
    # typing-boundary: dynamic runtime type form passed to pydantic.TypeAdapter
    return TypeAdapter(target_type, config=eff_cfg)  # ty: ignore[invalid-type-form]


class _PydanticJsonbAdapter(TypeDecorator[object, object]):
    """Pydantic v2 `TypeAdapter`-backed JSONB bind/result adapter."""

    impl = "jsonb"

    def __init__(self, target_type: object) -> None:
        self._target = target_type
        self._adapter: _TypeAdapterProto = build_type_adapter(target_type)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _PydanticJsonbAdapter) and self._target == other._target

    def __hash__(self) -> int:
        return hash((_PydanticJsonbAdapter, self._target))

    def validate_value(self, value: object) -> object:
        return self._adapter.validate_python(value)

    def process_bind_param(self, value: object) -> EncodedJsonBytes:
        validated = self._adapter.validate_python(value)
        return EncodedJsonBytes(self._adapter.dump_json(validated))

    def process_result_value(self, value: object) -> object:
        if isinstance(value, (str, bytes)):
            return self._adapter.validate_json(value)
        return self._adapter.validate_python(value)


def resolve_jsonb_type(
    ann: object,
    *,
    col_origin: object = None,
) -> ResolvedType:
    """Validate and resolve a typed `pg.jsonb()` annotation (BaseModel/dataclass/TypedDict)."""
    raw = unwrap_type_aliases(ann)
    if col_origin is not None and get_origin(raw) is col_origin:
        raw = unwrap_type_aliases(get_args(raw)[0])
    arms, nullable = _extract_jsonb_arms(raw)
    if not arms or any(not _is_valid_jsonb_arm(a) for a in arms):
        raise SchemaLintError(
            f"Untyped JSONB bags are forbidden in pg.jsonb(): got {ann!r}. "
            "Pass a typed Pydantic BaseModel, @dataclass, TypedDict, or union of them."
        )
    inner_target = _strip_none_from_target(raw) if nullable else raw
    adapter = _PydanticJsonbAdapter(inner_target)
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
    immutable: bool = False,
    secret: bool = False,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    default = coerce_expr_default(default)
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
        immutable=immutable,
        secret=secret,
        comment=comment,
        is_jsonb=True,
    )

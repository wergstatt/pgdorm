"""Deferred Pydantic BaseModel validators for flat and nested `.into(...)` hydration."""

from functools import lru_cache
from typing import Protocol


class PydanticTupleValidator(Protocol):
    """Minimal validator protocol matching `pydantic_core.SchemaValidator`."""

    def validate_python(self, value: object, /) -> object: ...


def _is_pydantic_row_model(model_cls: object) -> bool:
    if not isinstance(model_cls, type):
        return False
    try:
        from pydantic import BaseModel, RootModel  # noqa: PLC0415
    except ImportError:
        return False
    return issubclass(model_cls, BaseModel) and not issubclass(model_cls, RootModel)


class _DictBackedTupleValidator:
    __slots__ = ("_fields", "_validator")

    def __init__(self, validator: PydanticTupleValidator, fields: tuple[str, ...]) -> None:
        self._validator = validator
        self._fields = fields

    def validate_python(self, value: object, /) -> object:
        if not isinstance(value, tuple):
            return self._validator.validate_python(value)
        return self._validator.validate_python(dict(zip(self._fields, value, strict=True)))


@lru_cache(maxsize=512)
def compile_pydantic_dict_validator(model_cls: object) -> PydanticTupleValidator | None:
    """Return a cached `TypeAdapter` validator for a Pydantic `BaseModel`, or `None`."""
    if not _is_pydantic_row_model(model_cls):
        return None
    from pydantic import TypeAdapter  # noqa: PLC0415

    adapter = TypeAdapter(model_cls)  # ty: ignore[invalid-type-form]
    return adapter.validator


@lru_cache(maxsize=512)
def compile_pydantic_tuple_validator(
    model_cls: object,
    field_names: tuple[str, ...],
) -> PydanticTupleValidator | None:
    """Return a cached positional-tuple validator for a Pydantic `BaseModel`, or `None`."""
    dict_validator = compile_pydantic_dict_validator(model_cls)
    if dict_validator is None:
        return None
    return _DictBackedTupleValidator(dict_validator, field_names)

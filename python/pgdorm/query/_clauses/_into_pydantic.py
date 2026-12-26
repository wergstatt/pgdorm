"""Cached Pydantic v2 validator compilers for `.into(Model)` hydration targets."""

import typing
from collections.abc import Mapping
from functools import lru_cache


@lru_cache(maxsize=256)
def compile_pydantic_dict_validator(
    model: type[object],
) -> typing.Callable[[dict[str, object]], object] | None:
    """Return a cached `TypeAdapter(model).validate_python` for `BaseModel` targets."""
    if not (
        isinstance(model, type)
        and isinstance(getattr(model, "model_fields", None), Mapping)
        and callable(getattr(model, "model_validate", None))
    ):
        return None
    from pydantic import (  # noqa: PLC0415 — optional [pydantic] extra
        BaseModel,
        RootModel,
        TypeAdapter,
    )

    if not issubclass(model, BaseModel) or issubclass(model, RootModel):
        return None
    return TypeAdapter(model).validate_python


class _PydanticTupleValidator:
    __slots__ = ("_field_order", "_validate")

    def __init__(
        self,
        field_order: tuple[str, ...],
        validate: typing.Callable[[dict[str, object]], object],
    ) -> None:
        self._field_order = field_order
        self._validate = validate

    def validate_python(self, vals: tuple[object, ...]) -> object:
        return self._validate(dict(zip(self._field_order, vals, strict=True)))


@lru_cache(maxsize=256)
def compile_pydantic_tuple_validator(
    model: type[object],
    field_order: tuple[str, ...],
) -> _PydanticTupleValidator | None:
    """Return a cached tuple-to-dict adapter for `BaseModel` targets."""
    validate = compile_pydantic_dict_validator(model)
    return _PydanticTupleValidator(field_order, validate) if validate is not None else None

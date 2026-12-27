"""Cached Pydantic v2 `SchemaValidator` compilers for flat and nested `.into(...)` hydration."""

from functools import lru_cache
from types import GenericAlias
from typing import Protocol

from pydantic import BaseModel, RootModel

from pgdorm.model import build_type_adapter


class PydanticValidator(Protocol):
    """Structural interface shared by `SchemaValidator` and `PluggableSchemaValidator`."""

    def validate_python(
        self,
        input: object,  # noqa: A002 — matches pydantic_core.SchemaValidator signature
        /,
        *,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> object: ...


def is_pydantic_row_model(model_cls: object) -> bool:
    """Return True if `model_cls` is a non-`RootModel` Pydantic `BaseModel` subclass."""
    return (
        isinstance(model_cls, type)
        and issubclass(model_cls, BaseModel)
        and not issubclass(model_cls, RootModel)
    )


@lru_cache(maxsize=512)
def compile_pydantic_dict_validator(model_cls: object) -> PydanticValidator | None:
    """Return a cached single-row `SchemaValidator` for a Pydantic `BaseModel`, or `None`."""
    if not is_pydantic_row_model(model_cls):
        return None
    return build_type_adapter(model_cls).validator


@lru_cache(maxsize=512)
def compile_pydantic_list_validator(model_cls: object) -> PydanticValidator | None:
    """Return a cached batch `list[Model]` `SchemaValidator` for a Pydantic `BaseModel`."""
    if not is_pydantic_row_model(model_cls):
        return None
    return build_type_adapter(GenericAlias(list, (model_cls,))).validator


__all__ = [
    "PydanticValidator",
    "compile_pydantic_dict_validator",
    "compile_pydantic_list_validator",
    "is_pydantic_row_model",
]

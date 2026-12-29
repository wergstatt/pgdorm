"""Cached Pydantic v2 `SchemaValidator` compilers for flat and nested `.into(...)` hydration."""

import sys
from functools import lru_cache
from types import GenericAlias
from typing import Protocol

from pgdorm.model import build_type_adapter


class PydanticValidator(Protocol):
    """Structural interface shared by `SchemaValidator` and `PluggableSchemaValidator`."""

    def validate_python(
        self,
        input: object,  # noqa: A002
        /,
        *,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> object: ...


def is_pydantic_row_model(model_cls: object) -> bool:
    """Return True if `model_cls` is a non-`RootModel` Pydantic `BaseModel` subclass."""
    if not isinstance(model_cls, type) or (
        "pydantic" not in sys.modules and not hasattr(model_cls, "__pydantic_fields__")
    ):
        return False
    from pydantic import BaseModel, RootModel  # noqa: PLC0415

    return issubclass(model_cls, BaseModel) and not issubclass(model_cls, RootModel)


@lru_cache(maxsize=512)
def compile_pydantic_dict_validator(model_cls: object) -> PydanticValidator | None:
    """Return a cached single-row `SchemaValidator` for a Pydantic `BaseModel`, or `None`."""
    return build_type_adapter(model_cls).validator if is_pydantic_row_model(model_cls) else None


@lru_cache(maxsize=512)
def compile_pydantic_list_validator(model_cls: object) -> PydanticValidator | None:
    """Return a cached batch `list[Model]` `SchemaValidator` for a Pydantic `BaseModel`."""
    if not is_pydantic_row_model(model_cls):
        return None
    return build_type_adapter(GenericAlias(list, (model_cls,))).validator

"""Typed PostgreSQL GUC session setting descriptor (`Setting`)."""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum, IntEnum
from typing import Literal, overload
from uuid import UUID

from pgdorm.model._expr._ast import CastNode, ExprNode, FuncNode, LitNode
from pgdorm.model._expr._expr import Expr
from pgdorm.model._expr._idents import validate_guc_name
from pgdorm.model._expr._setting import SettingBase
from pgdorm.model._expr._table_meta import try_table_meta

type SettingValue = str | int | bool | UUID | Decimal | IntEnum

_SETTING_SUPPORTED_TYPES: dict[type[object], str] = {
    str: "text",
    int: "int8",
    bool: "bool",
    UUID: "uuid",
    Decimal: "numeric",
}


def _resolve_setting_pg_type(value_type: object) -> str:
    if not isinstance(value_type, type):
        raise TypeError(f"pg.setting() requires a supported Python type, got {value_type!r}")
    if value_type in _SETTING_SUPPORTED_TYPES:
        return _SETTING_SUPPORTED_TYPES[value_type]
    if (
        issubclass(value_type, Enum)
        and (meta := try_table_meta(value_type)) is not None
        and meta.is_type_table
    ):
        return "int4"
    raise TypeError(
        f"Unsupported pg.setting() value_type {value_type.__name__!r}; "
        "expected str, int, bool, UUID, Decimal, or a pg.TypeTable."
    )


def _encode_bool_setting(name: str, val: object) -> str:
    if not isinstance(val, bool):
        raise TypeError(f"Setting {name!r} expects bool, got {type(val).__name__}")
    return "true" if val else "false"


def _encode_int_setting(name: str, val: object) -> str:
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Setting {name!r} expects int, got {type(val).__name__}")
    return str(val)


def _encode_str_setting(name: str, val: object) -> str:
    if not isinstance(val, str):
        raise TypeError(f"Setting {name!r} expects str, got {type(val).__name__}")
    return val


def _encode_uuid_setting(name: str, val: object) -> str:
    if not isinstance(val, UUID):
        raise TypeError(f"Setting {name!r} expects UUID, got {type(val).__name__}")
    return str(val)


def _encode_decimal_setting(name: str, val: object) -> str:
    if not isinstance(val, Decimal):
        raise TypeError(f"Setting {name!r} expects Decimal, got {type(val).__name__}")
    if not val.is_finite():
        raise ValueError(f"Setting {name!r} expects a finite Decimal, got {val!r}")
    return str(val)


_SETTING_ENCODERS: dict[type[object], Callable[[str, object], str]] = {
    bool: _encode_bool_setting,
    int: _encode_int_setting,
    str: _encode_str_setting,
    UUID: _encode_uuid_setting,
    Decimal: _encode_decimal_setting,
}


@dataclass(frozen=True, kw_only=True, slots=True)
class Setting[T](SettingBase):
    """Typed PostgreSQL GUC session setting descriptor (`pg.setting('app.tenant_id', int)`)."""

    name: str
    value_type: type[T]
    pg_type: str = ""

    def __post_init__(self) -> None:
        validate_guc_name(self.name)
        object.__setattr__(self, "pg_type", _resolve_setting_pg_type(self.value_type))

    def encode(self, value: T) -> str:
        vt: type[object] = self.value_type
        enc = _SETTING_ENCODERS.get(vt)
        if enc is not None:
            return enc(self.name, value)
        if not isinstance(value, vt):
            raise TypeError(
                f"Setting {self.name!r} expects {vt.__name__}, got {type(value).__name__}"
            )
        return str(int(value.value)) if isinstance(value, Enum) else str(value)

    @overload
    def current(self, *, missing_ok: Literal[False], empty_as_null: Literal[False]) -> Expr[T]: ...
    @overload
    def current(self, *, missing_ok: bool = True, empty_as_null: bool = True) -> Expr[T | None]: ...
    def current(
        self,
        *,
        missing_ok: bool = True,
        empty_as_null: bool = True,
    ) -> Expr[T] | Expr[T | None]:
        call: ExprNode = FuncNode(
            name="current_setting",
            args=(
                LitNode(value=self.name, pg_type="text"),
                LitNode(value=missing_ok, pg_type="bool"),
            ),
        )
        if empty_as_null:
            call = FuncNode(name="nullif", args=(call, LitNode(value="", pg_type="text")))
        if self.pg_type != "text":
            call = CastNode(expr=call, pg_type=self.pg_type)
        return Expr(call, pg_type=self.pg_type)


__all__ = ["Setting", "SettingValue"]

"""Typed PostgreSQL GUC setting descriptors (`pg.setting`)."""

import re
from dataclasses import dataclass, field
from decimal import Decimal
from enum import IntEnum
from typing import Literal, overload
from uuid import UUID

from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr import Expr
from pgdorm.model._expr_builders import make_func_expr
from pgdorm.model._types import PgValue, SchemaLintError, is_plain_int

type SettingValue = str | int | bool | UUID | Decimal | IntEnum

_GUC_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")

_SETTING_PG_TYPES: frozendict[type[object], str] = frozendict(
    {
        str: "text",
        int: "int8",
        bool: "bool",
        UUID: "uuid",
        Decimal: "numeric",
    }
)


def _validate_guc_name(name: str) -> str:
    if not isinstance(name, str) or not _GUC_NAME_RE.fullmatch(name):
        raise SchemaLintError(
            f"Invalid PostgreSQL GUC setting name {name!r}; expected ASCII identifier "
            "segments separated by dots (e.g. 'app.tenant_id' or 'statement_timeout')."
        )
    return name


def _resolve_setting_pg_type(value_type: object) -> str:
    if not isinstance(value_type, type):
        raise TypeError(
            f"pg.setting(..., value_type=...) requires a supported Python type, got {value_type!r}"
        )
    if (pg_ty := _SETTING_PG_TYPES.get(value_type)) is not None:
        return pg_ty
    if issubclass(value_type, IntEnum):
        return "int4"
    raise TypeError(
        f"Unsupported pg.setting() value_type {value_type.__name__!r}; "
        "supported types are str, int, bool, UUID, Decimal, and IntEnum subclasses."
    )


def _encode_setting_value(name: str, value_type: type[object], val: object) -> str:
    if value_type is bool:
        if not isinstance(val, bool):
            raise TypeError(f"Setting {name!r} expects bool, got {type(val).__name__}")
        return "true" if val else "false"
    if value_type is int:
        if not is_plain_int(val):
            raise TypeError(f"Setting {name!r} expects int, got {type(val).__name__}")
        return str(val)
    if not isinstance(val, value_type):
        raise TypeError(f"Setting {name!r} expects {value_type.__name__}, got {type(val).__name__}")
    if isinstance(val, Decimal) and not val.is_finite():
        raise ValueError(f"Setting {name!r} requires a finite Decimal, got {val!r}")
    if isinstance(val, IntEnum):
        return str(int(val))
    return str(val)


class SettingBase:
    """Non-generic base for `Setting[T]` so heterogeneous `local_settings` maps avoid `Any`."""

    __slots__ = ()
    name: str
    pg_type: str

    def _encode_raw(self, val: object) -> str:
        raise NotImplementedError  # pragma: no cover


@dataclass(frozen=True, kw_only=True, slots=True)
class Setting[T = PgValue](SettingBase):
    """Typed PostgreSQL GUC descriptor for `current_setting(...)` and `local_settings`."""

    name: str
    value_type: type[T]
    pg_type: str = field(init=False)

    def __post_init__(self) -> None:
        _validate_guc_name(self.name)
        object.__setattr__(self, "pg_type", _resolve_setting_pg_type(self.value_type))

    def _encode_raw(self, val: object) -> str:
        return _encode_setting_value(self.name, self.value_type, val)

    def encode(self, val: T) -> str:
        """Validate and format a typed Python value as a PostgreSQL GUC string."""
        return self._encode_raw(val)

    @overload
    def current(
        self, *, missing_ok: Literal[False], empty_as_null: Literal[False] = False
    ) -> Expr[T]: ...

    @overload
    def current(
        self, *, missing_ok: bool = True, empty_as_null: bool = False
    ) -> Expr[T | None]: ...

    def current(
        self, *, missing_ok: bool = True, empty_as_null: bool = False
    ) -> Expr[T] | Expr[T | None]:
        """Build a typed `current_setting(...)` expression, optionally casting from text."""
        raw: Expr[T | None] = make_func_expr(
            "current_setting", (self.name, missing_ok), pg_type="text"
        )
        if empty_as_null:
            raw = make_func_expr("nullif", (raw, ""), pg_type="text")
        if self.pg_type == "text":
            return raw
        return Expr(RustExpr.cast(raw._rust, self.pg_type), pg_type=self.pg_type)


def setting[T: SettingValue](name: str, value_type: type[T]) -> Setting[T]:
    """Declare a typed PostgreSQL GUC setting handle."""
    return Setting(name=name, value_type=value_type)

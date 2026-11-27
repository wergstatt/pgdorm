from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum, IntEnum
from functools import singledispatch
from string.templatelib import Interpolation, Template
from textwrap import dedent
from typing import Any
from uuid import UUID

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.schema import Col, Range, Table


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True, kw_only=True, slots=True)
class Ident:
    name: str
    schema: str | None = None

    def to_sql(self) -> str:
        if self.schema is not None:
            return f"{quote_ident(self.schema)}.{quote_ident(self.name)}"
        return quote_ident(self.name)


@dataclass(frozen=True, kw_only=True, slots=True)
class RawFragment:
    sql: str


def ident(name: str, *, schema: str | None = None) -> Ident:
    return Ident(name=name, schema=schema)


def raw(fragment: str) -> RawFragment:
    return RawFragment(sql=fragment)


def _const_pg_type(pg_type: str) -> Callable[[Any], str]:
    def _fn(_: Any) -> str:
        return pg_type

    return _fn


@singledispatch
def infer_pg_type(value: Any) -> str:
    if value is None:
        return "text"
    raise TypeError(f"Cannot infer PostgreSQL type for template parameter {value!r}")


for _py_type, _pg_type in (
    (bool, "bool"),
    (int, "int8"),
    (float, "float8"),
    (str, "text"),
    (bytes, "bytea"),
    (UUID, "uuid"),
    (datetime, "timestamptz"),
    (Decimal, "numeric"),
    (IntEnum, "int4"),
):
    infer_pg_type.register(_py_type, _const_pg_type(_pg_type))


@infer_pg_type.register(Enum)
def _(value: Enum) -> str:
    return infer_pg_type(value.value)


@infer_pg_type.register(Range)
def _(value: Range[Any]) -> str:
    sample = value.lower if value.lower is not None else value.upper
    return "tstzrange" if isinstance(sample, datetime) else "int8range"


@infer_pg_type.register(list)
def _(value: list[Any]) -> str:
    return f"{infer_pg_type(value[0])}[]" if value else "text[]"


@dataclass(frozen=True, kw_only=True, slots=True)
class Sql:
    text: str
    params: tuple[Any, ...]
    param_types: tuple[str, ...]
    cacheable: bool = True

    def compile(self, *, cache_prepared: bool | None = None) -> RustCompiledQuery:
        effective_cache = self.cacheable if cache_prepared is None else cache_prepared
        return RustCompiledQuery.compile_raw(
            self.text,
            list(self.params),
            list(self.param_types),
            effective_cache,
        )


def render_template(template: Template, *, search_path: str | None = None) -> Sql:
    parts: list[str] = []
    params: list[Any] = []
    param_types: list[str] = []
    cacheable = True

    for item in template:
        match item:
            case str():
                parts.append(item)
            case Interpolation(value=val, format_spec=fmt):
                match val:
                    case Ident():
                        parts.append(val.to_sql())
                    case RawFragment():
                        # Dynamic raw SQL fragments vary SQL shape and must not poison caches.
                        cacheable = False
                        parts.append(val.sql)
                    case type() if issubclass(val, Table):
                        schema = val.__pg_schema__ or search_path
                        if schema is not None:
                            parts.append(f"{quote_ident(schema)}.{quote_ident(val.__pg_table__)}")
                        else:
                            parts.append(quote_ident(val.__pg_table__))
                    case Col():
                        parts.append(quote_ident(val.name))
                    case _:
                        params.append(val)
                        param_types.append(fmt if fmt else infer_pg_type(val))
                        parts.append(f"${len(params)}")

    return Sql(
        text=dedent("".join(parts)).strip(),
        params=tuple(params),
        param_types=tuple(param_types),
        cacheable=cacheable,
    )


def sql(template: Template, *, search_path: str | None = None) -> Sql:
    return render_template(template, search_path=search_path)

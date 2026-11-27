from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum, IntEnum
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


def infer_pg_type(value: Any) -> str:
    if value is None:
        return "text"
    if isinstance(value, IntEnum):
        return "int4"
    if isinstance(value, Enum):
        return infer_pg_type(value.value)
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int8"
    if isinstance(value, float):
        return "float8"
    if isinstance(value, str):
        return "text"
    if isinstance(value, bytes):
        return "bytea"
    if isinstance(value, UUID):
        return "uuid"
    if isinstance(value, datetime):
        return "timestamptz"
    if isinstance(value, Decimal):
        return "numeric"
    if isinstance(value, Range):
        sample = value.lower if value.lower is not None else value.upper
        if isinstance(sample, datetime):
            return "tstzrange"
        return "int8range"
    if isinstance(value, list):
        if not value:
            return "text[]"
        return f"{infer_pg_type(value[0])}[]"
    raise TypeError(f"Cannot infer PostgreSQL type for template parameter {value!r}")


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
        if isinstance(item, str):
            parts.append(item)
            continue
        assert isinstance(item, Interpolation)
        val = item.value
        if isinstance(val, Ident):
            parts.append(val.to_sql())
        elif isinstance(val, RawFragment):
            # Dynamic raw SQL fragments vary SQL shape and must not poison prepared caches.
            cacheable = False
            parts.append(val.sql)
        elif isinstance(val, type) and issubclass(val, Table):
            schema = val.__pg_schema__ or search_path
            if schema is not None:
                parts.append(f"{quote_ident(schema)}.{quote_ident(val.__pg_table__)}")
            else:
                parts.append(quote_ident(val.__pg_table__))
        elif isinstance(val, Col):
            parts.append(quote_ident(val.name))
        else:
            params.append(val)
            pg_type = item.format_spec if item.format_spec else infer_pg_type(val)
            param_types.append(pg_type)
            parts.append(f"${len(params)}")

    return Sql(
        text=dedent("".join(parts)).strip(),
        params=tuple(params),
        param_types=tuple(param_types),
        cacheable=cacheable,
    )


def sql(template: Template, *, search_path: str | None = None) -> Sql:
    return render_template(template, search_path=search_path)

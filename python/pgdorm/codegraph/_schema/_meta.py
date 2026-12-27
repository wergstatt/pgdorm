"""Pure-Python CodeGraph schema constants and typed `SymbolMeta` payload."""

from collections.abc import Mapping
from dataclasses import dataclass

CODEGRAPH_SCHEMA = "_pgdc"
CODEGRAPH_SCHEMA_VERSION = 5
BASE_WORKSPACE = "main"
ENV_DSN_VAR = "PGDORM_CODEGRAPH_DSN"
ENV_WORKSPACE_VAR = "PGDORM_CODEGRAPH_WORKSPACE"


@dataclass(frozen=True, kw_only=True, slots=True)
class SymbolMeta:
    schema_name: str = ""
    sql_type: str = ""
    is_pk: bool = False
    is_fk: bool = False
    is_unique: bool = False
    is_nullable: bool = False
    is_read_only: bool = False
    is_abstract_table: bool = False
    is_property: bool = False
    constraint_kind: str = ""
    entrypoint_kind: str = ""
    route_path: str = ""
    comment: str = ""
    total_branches: int = 0
    covered_branches: int = 0
    missed_branches: int = 0
    executions: int = 0


def _as_str(val: object) -> str:
    return val if isinstance(val, str) else ""


def _as_bool(val: object) -> bool:
    return val is True


def _as_int(val: object) -> int:
    return val if (isinstance(val, int) and not isinstance(val, bool)) else 0


def symbol_meta_from_raw(raw: object) -> SymbolMeta:
    if isinstance(raw, SymbolMeta):
        return raw
    if not isinstance(raw, Mapping):
        return SymbolMeta()
    return SymbolMeta(
        schema_name=_as_str(raw.get("schema_name")),
        sql_type=_as_str(raw.get("sql_type")),
        is_pk=_as_bool(raw.get("is_pk")),
        is_fk=_as_bool(raw.get("is_fk")),
        is_unique=_as_bool(raw.get("is_unique")),
        is_nullable=_as_bool(raw.get("is_nullable")),
        is_read_only=_as_bool(raw.get("is_read_only")),
        is_abstract_table=_as_bool(raw.get("is_abstract_table")),
        is_property=_as_bool(raw.get("is_property")),
        constraint_kind=_as_str(raw.get("constraint_kind")),
        entrypoint_kind=_as_str(raw.get("entrypoint_kind")),
        route_path=_as_str(raw.get("route_path")),
        comment=_as_str(raw.get("comment")),
        total_branches=_as_int(raw.get("total_branches")),
        covered_branches=_as_int(raw.get("covered_branches")),
        missed_branches=_as_int(raw.get("missed_branches")),
        executions=_as_int(raw.get("executions")),
    )


def symbol_meta_to_sparse_dict(meta: SymbolMeta) -> dict[str, str | int | bool] | None:
    out: dict[str, str | int | bool] = {}
    for fname in SymbolMeta.__dataclass_fields__:
        val = getattr(meta, fname)
        if val not in ("", False, 0):
            out[fname] = val
    return out or None

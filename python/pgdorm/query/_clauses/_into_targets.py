import dataclasses
import types
import typing
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, IntEnum, StrEnum
from functools import lru_cache
from typing import Any, Literal

lazy from pydantic import BaseModel, RootModel, TypeAdapter

from pgdorm.model import AnyTable, ColBase, QueryBuildError, Table, TypeTable
from pgdorm.query._clauses._joins import (
    IncludeSpec,
)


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
    if not (
        isinstance(model, type)
        and isinstance(getattr(model, "model_fields", None), Mapping)
        and callable(getattr(model, "model_validate", None))
    ):
        return None
    if not issubclass(model, BaseModel) or issubclass(model, RootModel):
        return None
    return _PydanticTupleValidator(field_order, TypeAdapter(model).validate_python)


type PostProcessPair = tuple[type[object] | None, object | None]

type _PlanLeaf = int | tuple[int, type[object] | None, object | None]

type _PlanTable = tuple[AnyTable, bool, int, int]

type _PlanCollectionTable = tuple[Literal["table"], int, AnyTable, bool, tuple[str, ...]]

type _PlanCollectionDtoField = tuple[str, str, type[object] | None, object | None]

type _PlanCollectionDto = tuple[
    Literal["dto"], int, type[object], bool, tuple[bool, tuple[_PlanCollectionDtoField, ...]]
]

type _PlanCollection = _PlanCollectionTable | _PlanCollectionDto

type _PlanField = (
    tuple[str, _PlanLeaf]
    | tuple[str, _PlanTable]
    | tuple[str, _PlanCollection]
    | tuple[str, _PlanNode]
)

type _PlanNode = tuple[type[object], bool, bool, int, int, tuple[_PlanField, ...]]


@dataclass(frozen=True, kw_only=True, slots=True)
class _BoundSource:
    table: AnyTable
    qualifier: str
    alias: str | None
    nullable: bool


def _is_row_model(obj: object) -> bool:
    return (
        isinstance(obj, type)
        and not issubclass(obj, Table)
        and (
            dataclasses.is_dataclass(obj)
            or (issubclass(obj, tuple) and isinstance(getattr(obj, "_fields", None), tuple))
            or isinstance(getattr(obj, "model_fields", None), Mapping)
        )
    )


def _is_kw_only(model: type[object]) -> bool:
    if dataclasses.is_dataclass(model):
        return any(f.kw_only for f in dataclasses.fields(model) if f.init)
    return isinstance(getattr(model, "model_fields", None), Mapping)


def _is_optional_hint(ann: object) -> bool:
    if ann is None or ann is object or ann is Any:  # typing-boundary: dynamic untyped annotation
        return True
    return typing.get_origin(ann) in (types.UnionType, typing.Union) and type(
        None
    ) in typing.get_args(ann)


def _unwrap_type(ann: object) -> tuple[type[object], bool] | None:
    if typing.get_origin(ann) in (types.UnionType, typing.Union):
        args = typing.get_args(ann)
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1 and isinstance(non_none[0], type):
            return non_none[0], len(non_none) < len(args)
        return None
    return (ann, False) if isinstance(ann, type) else None


def _unwrap_enum_annotation(ann: object) -> type[Enum] | None:
    unwrapped = _unwrap_type(ann)
    if unwrapped is None:
        return None
    cls = unwrapped[0]
    if issubclass(cls, Enum) and cls not in (Enum, IntEnum, StrEnum, TypeTable):
        return cls
    return None


def resolve_field_post(col: ColBase | None, ann: object) -> PostProcessPair | None:
    enum_cls: type[object] | None = _unwrap_enum_annotation(ann)
    if enum_cls is None and col is not None:
        enum_cls = col.enum_type
    type_dec = col.type_decorator if col is not None else None
    return (enum_cls, type_dec) if (enum_cls is not None or type_dec is not None) else None


def wrap_flat_into_target(
    model: type[object], source_cols: Mapping[str, ColBase | None]
) -> type[object]:
    hints = typing.get_type_hints(model)
    allowed = set(hints)
    if isinstance(nt_fields := getattr(model, "_fields", None), tuple):
        allowed.update(str(f) for f in nt_fields)
    posts: dict[str, PostProcessPair] = {}
    for name, col in source_cols.items():
        if name in allowed and (post := resolve_field_post(col, hints.get(name))) is not None:
            posts[name] = post
    for fname, ann in hints.items():
        if fname not in posts and (post := resolve_field_post(None, ann)) is not None:
            posts[fname] = post
    if not posts:
        return model
    return type(f"_FlatInto_{model.__name__}", (), {"__pg_into_plan__": (model, posts)})


def _unwrap_nested_model(ann: object) -> tuple[type[object], bool] | None:
    unwrapped = _unwrap_type(ann)
    return unwrapped if unwrapped is not None and _is_row_model(unwrapped[0]) else None


def _unwrap_nested_table(ann: object) -> tuple[AnyTable, bool] | None:
    unwrapped = _unwrap_type(ann)
    if unwrapped is None:
        return None
    cls, is_opt = unwrapped
    if issubclass(cls, (Table, TypeTable)) and cls not in (Table, TypeTable):
        return cls, is_opt
    return None


def _unwrap_collection(ann: object) -> tuple[type[object], bool, bool] | None:
    """Return `(elem_cls, is_tuple, is_table)` for `list[Elem]` / `tuple[Elem, ...]`."""
    origin = typing.get_origin(ann)
    args = typing.get_args(ann)
    if origin is list and len(args) == 1 and isinstance(args[0], type):
        elem, is_tuple = args[0], False
    elif origin is tuple and len(args) == 2 and args[1] is Ellipsis and isinstance(args[0], type):
        elem, is_tuple = args[0], True
    else:
        return None
    if issubclass(elem, (Table, TypeTable)) and elem not in (Table, TypeTable):
        return elem, is_tuple, True
    if _is_row_model(elem):
        return elem, is_tuple, False
    return None


def _is_scalar_collection_col(
    fname: str, current: _BoundSource, includes: tuple[IncludeSpec, ...]
) -> bool:
    if any(fname in (inc.name, inc.child.table.__pg_table__) for inc in includes):
        return False
    col = current.table.__pg_columns__.get(fname)
    return col is not None and (col.pg_type in ("json", "jsonb") or col.pg_type.endswith("[]"))


def _is_scalar_type_table_col(
    fname: str,
    tbl_cls: AnyTable,
    current: _BoundSource,
    all_sources: tuple[_BoundSource, ...],
    *,
    is_root: bool = False,
) -> bool:
    if not issubclass(tbl_cls, TypeTable):
        return False
    if any(fname in (s.alias, s.table.__pg_table__) for s in all_sources):
        return False
    if (col := current.table.__pg_columns__.get(fname)) is not None:
        return col.enum_type is tbl_cls
    if is_root:
        return any(
            (c := s.table.__pg_columns__.get(fname)) is not None and c.enum_type is tbl_cls
            for s in all_sources[1:]
        )
    return False


def _is_scalar_jsonb_col(
    fname: str,
    current: _BoundSource,
    all_sources: tuple[_BoundSource, ...],
    *,
    is_root: bool = False,
) -> bool:
    if any(fname in (s.alias, s.table.__pg_table__) for s in all_sources):
        return False
    if (col := current.table.__pg_columns__.get(fname)) is not None:
        return col.pg_type in ("json", "jsonb")
    if is_root:
        return any(
            (c := s.table.__pg_columns__.get(fname)) is not None and c.pg_type in ("json", "jsonb")
            for s in all_sources[1:]
        )
    return False


def _scalar_field_names(model: type[object], fields: tuple[str, ...]) -> tuple[str, ...]:
    hints = typing.get_type_hints(model)
    return tuple(
        f
        for f in fields
        if _unwrap_nested_model(hints.get(f)) is None and _unwrap_nested_table(hints.get(f)) is None
    )


def _pick_unique_source(
    hits: list[_BoundSource], parent_cls: type[object], rel_field: str, sub_cls: type[object]
) -> _BoundSource | None:
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        names = [s.qualifier for s in hits]
        raise QueryBuildError(
            f"Nested field {rel_field!r} ({sub_cls.__name__}) on {parent_cls.__name__} "
            f"ambiguously matches multiple joined tables: {names}; use Table.alias({rel_field!r})"
        )
    return None


def _try_match_joined_source(
    parent_cls: type[object],
    rel_field: str,
    sub_cls: type[object],
    scalars: tuple[str, ...],
    joined: tuple[_BoundSource, ...],
) -> _BoundSource | None:
    exact = [s for s in joined if rel_field in (s.alias, s.table.__pg_table__)]
    if (hit := _pick_unique_source(exact, parent_cls, rel_field, sub_cls)) is not None:
        return hit
    by_cols = (
        [s for s in joined if all(f in s.table.__pg_columns__ for f in scalars)] if scalars else []
    )
    return _pick_unique_source(by_cols, parent_cls, rel_field, sub_cls)


def _match_table_source(
    parent_cls: type[object],
    rel_field: str,
    target_cls: AnyTable,
    all_sources: tuple[_BoundSource, ...],
) -> _BoundSource:
    by_name = [s for s in all_sources if rel_field in (s.alias, s.table.__pg_table__)]
    if by_name:
        compat = [s for s in by_name if issubclass(s.table, target_cls)]
        if not compat:
            actual = by_name[0].table.__name__
            raise QueryBuildError(
                f"Nested table field {rel_field!r} ({target_cls.__name__}) on "
                f"{parent_cls.__name__} matches source {rel_field!r} ({actual}), "
                f"which is not a {target_cls.__name__}"
            )
        hit = _pick_unique_source(compat, parent_cls, rel_field, target_cls)
        assert hit is not None
        return hit
    exact_cls = [s for s in all_sources if s.table is target_cls]
    if (hit := _pick_unique_source(exact_cls, parent_cls, rel_field, target_cls)) is not None:
        return hit
    sub_cls = [s for s in all_sources if issubclass(s.table, target_cls)]
    if (hit := _pick_unique_source(sub_cls, parent_cls, rel_field, target_cls)) is not None:
        return hit
    raise QueryBuildError(
        f"Nested table field {rel_field!r} ({target_cls.__name__}) on {parent_cls.__name__} "
        "does not match any FROM/JOIN table; add .join(...) for it"
    )


def _resolve_scalar(
    model: type[object],
    field_name: str,
    current: _BoundSource,
    joined: tuple[_BoundSource, ...],
    *,
    is_root: bool,
) -> tuple[tuple[str, str], str, _BoundSource]:
    if field_name in current.table.__pg_columns__:
        col = current.table.__pg_columns__[field_name]
        qual = current.alias or current.table.__pg_table__
        return (qual, field_name), col.pg_type, current
    if is_root and joined:
        hits = [s for s in joined if field_name in s.table.__pg_columns__]
        if len(hits) == 1:
            col = hits[0].table.__pg_columns__[field_name]
            return (hits[0].qualifier, field_name), col.pg_type, hits[0]
        if len(hits) > 1:
            names = [s.qualifier for s in hits]
            raise QueryBuildError(
                f"Field {field_name!r} on {model.__name__} is ambiguous across joined tables: "
                f"{names}"
            )
    raise QueryBuildError(
        f"Row model {model.__name__} field {field_name!r} does not exist on "
        f"{current.table.__name__}"
    )

"""Row-model `.into(...)` field post-processing and hydration plan descriptors."""

import dataclasses
import types
import typing
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum
from typing import Annotated, Any, NewType, TypeAliasType, Union, get_args, get_origin

from pgdorm.enums import PgInfinity
from pgdorm.model import ColBase, Interval, QueryBuildError, TableMeta, TypeTableMeta

type FieldPostSpec = tuple[
    type[Enum] | None,
    object | None,
    bool,
    bool,
    str | None,
    str,
]

_TEMPORAL_INF_TYPES = (date, datetime, timedelta, Interval)


def unwrap_type_annotation(ann: object) -> object:
    """Peel `TypeAliasType`, `Annotated`, and `NewType` wrappers."""
    cur = ann
    while True:
        if isinstance(cur, TypeAliasType):
            cur = cur.__value__
            continue
        if isinstance(cur, NewType):
            cur = cur.__supertype__
            continue
        if get_origin(cur) is Annotated:
            cur = get_args(cur)[0]
            continue
        return cur


def split_union_members(ann: object) -> tuple[object, ...]:
    """Flatten top-level union members while unwrapping aliases/Annotated/NewType."""
    unwrapped = unwrap_type_annotation(ann)
    origin = get_origin(unwrapped)
    if origin is Union or origin is types.UnionType:
        members: list[object] = []
        for arm in get_args(unwrapped):
            members.extend(split_union_members(arm))
        return tuple(members)
    return (unwrapped,)


def is_optional_annotation(ann: object) -> bool:
    """Return True if `None`, `Any`, or `object` is accepted by `ann`."""
    return any(
        member in (type(None), Any, object)  # typing-boundary: dynamic user annotation
        for member in split_union_members(ann)
    )


def unwrap_optional_inner(ann: object) -> object | None:
    """If `ann` is `T | None`, return `T`; otherwise return unwrapped `ann`."""
    members = [m for m in split_union_members(ann) if m is not type(None)]
    if len(members) == 1:
        return members[0]
    return None


def is_row_model_cls(cls: object) -> bool:
    """Return True for `@dataclass`, `NamedTuple`, or Pydantic `BaseModel` row models."""
    if not isinstance(cls, type):
        return False
    if isinstance(cls, (TableMeta, TypeTableMeta)):
        return False
    if dataclasses.is_dataclass(cls):
        return True
    if issubclass(cls, tuple) and hasattr(cls, "_fields"):
        return True
    return _is_pydantic_base_model(cls)


def _is_pydantic_base_model(cls: type[object]) -> bool:
    if not hasattr(cls, "model_fields"):
        return False
    try:
        from pydantic import BaseModel, RootModel  # noqa: PLC0415
    except ImportError:
        return False
    return issubclass(cls, BaseModel) and not issubclass(cls, RootModel)


def _safe_type_hints(cls: type[object]) -> dict[str, object]:
    try:
        return typing.get_type_hints(cls, include_extras=True)
    except NameError, TypeError, AttributeError, ValueError:
        return dict(getattr(cls, "__annotations__", {}))


def extract_row_model_fields(cls: type[object]) -> tuple[tuple[str, object], ...]:
    """Extract ordered `(field_name, annotation)` pairs for a row model class."""
    hints = _safe_type_hints(cls)
    if dataclasses.is_dataclass(cls):
        return tuple((f.name, hints.get(f.name, f.type)) for f in dataclasses.fields(cls) if f.init)
    if issubclass(cls, tuple) and hasattr(cls, "_fields"):
        fields: tuple[str, ...] = getattr(cls, "_fields", ())
        # typing-boundary: untyped NamedTuple field defaults to Any
        return tuple((name, hints.get(name, Any)) for name in fields)
    model_fields: Mapping[str, object] | None = getattr(cls, "model_fields", None)
    if model_fields is not None:
        out: list[tuple[str, object]] = []
        for name, info in model_fields.items():
            alias = getattr(info, "alias", None)
            col_key = alias if isinstance(alias, str) and alias else name
            # typing-boundary: dynamic Pydantic model_fields annotation fallback
            ann = hints.get(name, getattr(info, "annotation", Any))
            out.append((col_key, ann))
        return tuple(out)
    raise TypeError(
        f"into() requires a @dataclass, NamedTuple, or Pydantic BaseModel, got {cls.__name__}"
    )


def _infer_interval_kind(col: ColBase | None, members: tuple[object, ...]) -> str | None:
    has_pg_iv = any(m is Interval for m in members)
    has_td = any(m is timedelta for m in members)
    if has_pg_iv and has_td:
        return None
    if has_pg_iv:
        return "pg_interval"
    if has_td:
        return "timedelta"
    if col is not None and col.pg_type == "interval":
        return "pg_interval" if getattr(col, "is_pg_interval", False) else "timedelta"
    return None


def _infer_enum_cls(col: ColBase | None, members: tuple[object, ...]) -> type[Enum] | None:
    for m in members:
        if isinstance(m, type) and issubclass(m, Enum) and m is not PgInfinity:
            return m
    if col is not None:
        col_enum = getattr(col, "enum_type", None) or getattr(col, "type_table", None)
        if isinstance(col_enum, type) and issubclass(col_enum, Enum):
            return col_enum
    return None


def resolve_field_post(
    col: ColBase | None,
    annotation: object,
    *,
    label: str,
) -> FieldPostSpec | None:
    """Resolve the 6-tuple runtime hydration post-processor spec for a projected field."""
    members = split_union_members(annotation)
    # typing-boundary: detect dynamic Any/object annotations on user DTOs
    is_dynamic = any(m in (Any, object) for m in members)
    type_dec = getattr(col, "type_decorator", None) if col is not None else None
    enum_cls = _infer_enum_cls(col, members)
    interval_kind = _infer_interval_kind(col, members)
    if is_dynamic and type_dec is None and enum_cls is None and interval_kind is None:
        return None
    allows_none = any(m is type(None) for m in members) or is_dynamic
    reject_none = not allows_none
    allows_inf = any(m is PgInfinity for m in members)
    is_temporal = any(isinstance(m, type) and issubclass(m, _TEMPORAL_INF_TYPES) for m in members)
    reject_inf = is_temporal and not allows_inf
    if (
        enum_cls is None
        and type_dec is None
        and not reject_none
        and not reject_inf
        and interval_kind is None
    ):
        return None
    return (enum_cls, type_dec, reject_none, reject_inf, interval_kind, label)


class _FlatIntoTarget:
    """Internal hydration carrier attaching `__pg_into_plan__` to a flat row model."""

    __slots__ = ("__pg_into_plan__",)

    def __init__(self, model_cls: type[object], post_map: dict[str, FieldPostSpec | None]) -> None:
        self.__pg_into_plan__ = (model_cls, post_map)


class _TuplePostTarget:
    """Internal hydration carrier attaching `__pg_tuple_post__` to a projected column tuple."""

    __slots__ = ("__pg_tuple_post__",)

    def __init__(self, posts: tuple[FieldPostSpec | None, ...]) -> None:
        self.__pg_tuple_post__ = posts


def wrap_flat_into_target(
    model_cls: type[object],
    col_map: Mapping[str, ColBase | None],
) -> object:
    """Return a flat hydration target for `model_cls` (unwrapped if no field needs coercion)."""
    fields = extract_row_model_fields(model_cls)
    post_map: dict[str, FieldPostSpec | None] = {}
    any_needed = False
    for fname, ann in fields:
        col = col_map.get(fname)
        spec = resolve_field_post(col, ann, label=f"{model_cls.__name__}.{fname}")
        post_map[fname] = spec
        if spec is not None:
            any_needed = True
    if not any_needed:
        return model_cls
    return _FlatIntoTarget(model_cls, post_map)


def build_tuple_post_target(
    items: Sequence[tuple[ColBase | None, str]],
) -> object | None:
    """Build a `__pg_tuple_post__` carrier when any projected column needs decoding."""
    posts: list[FieldPostSpec | None] = []
    any_needed = False
    for col, label in items:
        if col is None:
            posts.append(None)
            continue
        type_dec = getattr(col, "type_decorator", None)
        enum_cls = getattr(col, "enum_type", None) or getattr(col, "type_table", None)
        iv_kind = (
            ("pg_interval" if getattr(col, "is_pg_interval", False) else "timedelta")
            if col.pg_type == "interval"
            else None
        )
        if type_dec is None and enum_cls is None and iv_kind is None:
            posts.append(None)
            continue
        any_needed = True
        posts.append((enum_cls, type_dec, False, False, iv_kind, label))
    if not any_needed:
        return None
    return _TuplePostTarget(tuple(posts))


@dataclass(frozen=True, kw_only=True, slots=True)
class NestedScalarSlot:
    """Single scalar column projection inside a nested `.into(...)` hydration tree."""

    field_name: str
    col_index: int
    post: FieldPostSpec | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class NestedIncludeSlot:
    """Collection include projection inside a nested `.into(...)` hydration tree."""

    field_name: str
    alias: str
    elem_cls: type[object]
    col_indices: tuple[int, ...]
    col_names: tuple[str, ...]
    as_tuple: bool = False
    is_jsonb_rows: bool = False
    post_specs: tuple[FieldPostSpec | None, ...] = ()


def _encode_nested_plan(plan: NestedIntoPlan) -> tuple[object, ...]:
    by_name: dict[str, object] = {}
    for sc in plan.scalars:
        if sc.post is not None:
            by_name[sc.field_name] = (sc.col_index, *sc.post)
        else:
            by_name[sc.field_name] = sc.col_index
    for cname, child in plan.children:
        by_name[cname] = _encode_nested_plan(child)
    for inc in plan.includes:
        by_name[inc.field_name] = ("include", inc)
    if plan.field_order:
        fields = tuple((fn, by_name[fn]) for fn in plan.field_order if fn in by_name)
    else:
        fields = tuple(by_name.items())
    kind = "table" if plan.is_table else "model"
    return (plan.model_cls, kind, plan.optional, plan.presence_indices, None, fields)


@dataclass(frozen=True, kw_only=True, slots=True)
class NestedIntoPlan:
    """Recursive hydration plan for joined tables, nested DTOs, and `include()` collections."""

    model_cls: type[object]
    is_table: bool
    optional: bool
    presence_indices: tuple[int, ...]
    scalars: tuple[NestedScalarSlot, ...]
    children: tuple[tuple[str, NestedIntoPlan], ...]
    includes: tuple[NestedIncludeSlot, ...] = ()
    field_order: tuple[str, ...] = ()


class _NestedIntoTarget:
    """Hydration target wrapper carrying a tuple-encoded `__pg_nested_plan__`."""

    __slots__ = ("__pg_nested_plan__", "_plan")

    def __init__(self, plan: NestedIntoPlan) -> None:
        self._plan = plan
        self.__pg_nested_plan__ = _encode_nested_plan(plan)


def wrap_nested_into_target(plan: NestedIntoPlan) -> object:
    """Wrap a `NestedIntoPlan` for `hydration_target(...)` consumption by runtime."""
    return _NestedIntoTarget(plan)


def validate_into_model_cls(model_cls: object) -> type[object]:
    """Validate that `model_cls` is a valid `.into(...)` target (not a Table or dict)."""
    if isinstance(model_cls, (TableMeta, TypeTableMeta)):
        raise TypeError(
            f"{model_cls.__name__} is a pg.Table/TypeTable; pass a @dataclass, NamedTuple, "
            f"or Pydantic BaseModel to .into(...)"
        )
    if not is_row_model_cls(model_cls):
        name = model_cls.__name__ if isinstance(model_cls, type) else type(model_cls).__name__
        raise TypeError(
            f"into() requires a @dataclass, NamedTuple, or Pydantic BaseModel, got {name}"
        )
    if not isinstance(model_cls, type):
        raise QueryBuildError("into() expects a row model class")
    return model_cls

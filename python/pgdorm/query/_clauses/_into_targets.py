"""Row-model `.into(...)` field post-processing and hydration plan descriptors."""

import dataclasses
import types
import typing
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum
from typing import (
    Annotated,
    Any,
    NewType,
    TypeAliasType,
    Union,
    get_args,
    get_origin,
)

from pgdorm._compat import NamedTupleProto
from pgdorm.enums import PgInfinity
from pgdorm.model import ColBase, Interval, QueryBuildError, TableInfo, TableMeta, TypeTableMeta
from pgdorm.query._clauses._pydantic import is_pydantic_row_model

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


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class RowModelField:
    """Ordered field descriptor for a `@dataclass`, `NamedTuple`, or Pydantic `BaseModel`."""

    py_name: str
    candidates: tuple[str, ...]
    annotation: object
    has_non_none_default: bool = False

    @property
    def primary_key(self) -> str:
        return self.candidates[0]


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
    return is_pydantic_row_model(cls)


def _safe_type_hints(cls: type[object]) -> dict[str, object]:
    try:
        return typing.get_type_hints(cls, include_extras=True)
    except NameError, TypeError, AttributeError, ValueError:
        return dict(getattr(cls, "__annotations__", {}))


def _pydantic_field_candidates(py_name: str, info: object) -> tuple[str, ...]:
    from pydantic import AliasChoices  # noqa: PLC0415
    from pydantic.fields import FieldInfo  # noqa: PLC0415

    assert isinstance(info, FieldInfo)
    out: list[str] = []
    va = info.validation_alias
    if isinstance(va, str) and va:
        out.append(va)
    elif isinstance(va, AliasChoices):
        for choice in va.choices:
            if isinstance(choice, str) and choice and choice not in out:
                out.append(choice)
    if py_name not in out:
        out.append(py_name)
    return tuple(out)


def _extract_pydantic_field_specs(
    cls: type[object], hints: Mapping[str, object]
) -> tuple[RowModelField, ...]:
    from pydantic import BaseModel  # noqa: PLC0415

    assert issubclass(cls, BaseModel)
    return tuple(
        RowModelField(
            py_name=name,
            candidates=_pydantic_field_candidates(name, info),
            # typing-boundary: dynamic Pydantic model_fields annotation fallback
            annotation=hints.get(name, info.annotation if info.annotation is not None else Any),
            has_non_none_default=(
                not info.is_required()
                and (info.default_factory is not None or info.default is not None)
            ),
        )
        for name, info in cls.model_fields.items()
    )


def extract_row_model_field_specs(cls: type[object]) -> tuple[RowModelField, ...]:
    """Extract ordered `RowModelField` specs with alias/validation_alias candidates."""
    hints = _safe_type_hints(cls)
    if dataclasses.is_dataclass(cls):
        return tuple(
            RowModelField(
                py_name=f.name,
                candidates=(f.name,),
                annotation=hints.get(f.name, f.type),
                has_non_none_default=(
                    (f.default is not dataclasses.MISSING and f.default is not None)
                    or f.default_factory is not dataclasses.MISSING
                ),
            )
            for f in dataclasses.fields(cls)
            if f.init
        )
    if issubclass(cls, tuple) and isinstance(cls, NamedTupleProto):
        raw_nt_defaults = cls.__dict__.get("_field_defaults")
        nt_defaults = raw_nt_defaults if isinstance(raw_nt_defaults, Mapping) else {}
        return tuple(
            RowModelField(
                py_name=name,
                candidates=(name,),
                # typing-boundary: untyped NamedTuple field defaults to Any
                annotation=hints.get(name, Any),
                has_non_none_default=name in nt_defaults and nt_defaults[name] is not None,
            )
            for name in cls._fields
        )
    if is_pydantic_row_model(cls):
        return _extract_pydantic_field_specs(cls, hints)
    raise TypeError(
        f"into() requires a @dataclass, NamedTuple, or Pydantic BaseModel, got {cls.__name__}"
    )


def resolve_model_field_key(
    field: RowModelField,
    available: Mapping[str, object] | Sequence[str] | set[str] | frozenset[str],
) -> str | None:
    """Return the first candidate column/alias name for `field` present in `available`."""
    for cand in field.candidates:
        if cand in available:
            return cand
    return None


def resolve_required_model_fields(
    model_cls: type[object],
    field_specs: Sequence[RowModelField],
    available: Mapping[str, object],
    *,
    target_name: str,
) -> tuple[tuple[str, object], ...]:
    """Resolve every field in `field_specs` against `available` or raise `QueryBuildError`."""
    resolved: list[tuple[str, object]] = []
    missing: list[str] = []
    for fs in field_specs:
        key = resolve_model_field_key(fs, available)
        if key is None:
            missing.append(fs.primary_key)
        else:
            resolved.append((key, fs.annotation))
    if missing:
        raise QueryBuildError(
            f"Fields {missing} on {model_cls.__name__} do not exist on {target_name}"
        )
    return tuple(resolved)


def extract_row_model_fields(cls: type[object]) -> tuple[tuple[str, object], ...]:
    """Extract ordered `(field_name, annotation)` pairs for a row model class."""
    return tuple((f.primary_key, f.annotation) for f in extract_row_model_field_specs(cls))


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
        return "pg_interval" if col.is_pg_interval else "timedelta"
    return None


def _infer_enum_cls(col: ColBase | None, members: tuple[object, ...]) -> type[Enum] | None:
    for m in members:
        if isinstance(m, type) and issubclass(m, Enum) and m is not PgInfinity:
            return m
    if col is not None:
        col_enum = col.enum_type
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
    type_dec = col.type_decorator if col is not None else None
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


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class FlatIntoTarget:
    """Internal hydration carrier attaching typed post-processing to a flat row model."""

    model_cls: type[object]
    posts: tuple[tuple[str, FieldPostSpec | None], ...]


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class TuplePostTarget:
    """Internal hydration carrier attaching per-column post-processing to a tuple projection."""

    posts: tuple[FieldPostSpec | None, ...]


def wrap_flat_into_target(
    model_cls: type[object],
    col_map: Mapping[str, ColBase | None],
) -> object:
    """Return a flat hydration target for `model_cls` (unwrapped if no field needs coercion)."""
    field_specs = extract_row_model_field_specs(model_cls)
    post_items: list[tuple[str, FieldPostSpec | None]] = []
    any_needed = False
    for fspec in field_specs:
        key = resolve_model_field_key(fspec, col_map) or fspec.primary_key
        col = col_map.get(key)
        spec = resolve_field_post(col, fspec.annotation, label=f"{model_cls.__name__}.{key}")
        post_items.append((key, spec))
        if spec is not None:
            any_needed = True
    if not any_needed:
        return model_cls
    return FlatIntoTarget(model_cls=model_cls, posts=tuple(post_items))


def _col_tuple_post_spec(col: ColBase | None, label: str) -> FieldPostSpec | None:
    if col is None:
        return None
    type_dec = col.type_decorator
    raw_enum = col.enum_type
    enum_cls = raw_enum if isinstance(raw_enum, type) and issubclass(raw_enum, Enum) else None
    iv_kind = (
        ("pg_interval" if col.is_pg_interval else "timedelta")
        if col.pg_type == "interval"
        else None
    )
    if type_dec is None and enum_cls is None and iv_kind is None:
        return None
    owner_meta = TableInfo.try_of(col.owner)
    eff_label = (
        f"{owner_meta.table}.{col.name}" if owner_meta is not None and "." not in label else label
    )
    return (enum_cls, type_dec, False, False, iv_kind, eff_label)


def build_tuple_post_target(
    items: Sequence[tuple[ColBase | None, str]],
) -> object | None:
    """Build a `__pg_tuple_post__` carrier when any projected column needs decoding."""
    posts = [_col_tuple_post_spec(col, label) for col, label in items]
    if not any(p is not None for p in posts):
        return None
    return TuplePostTarget(posts=tuple(posts))


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class NestedScalarSlot:
    """Single scalar column projection inside a nested `.into(...)` hydration tree."""

    field_name: str
    col_index: int
    post: FieldPostSpec | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class NestedIncludeSlot:
    """Collection include projection inside a nested `.into(...)` hydration tree."""

    field_name: str
    alias: str
    elem_cls: type[object]
    col_indices: tuple[int, ...]
    col_names: tuple[str, ...]
    as_tuple: bool = False
    row_wrapped_cols: tuple[int, ...] = ()
    post_specs: tuple[FieldPostSpec | None, ...] = ()
    children: tuple[NestedIncludeSlot, ...] = ()
    field_order: tuple[str, ...] = ()
    packed_record: bool = False
    to_one: bool = False
    optional: bool = False


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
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


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class NestedIntoTarget:
    """Hydration target wrapper carrying a typed `NestedIntoPlan`."""

    plan: NestedIntoPlan


def wrap_nested_into_target(plan: NestedIntoPlan) -> object:
    """Wrap a `NestedIntoPlan` for `hydration_target(...)` consumption by runtime."""
    return NestedIntoTarget(plan=plan)


def validate_into_model_cls(model_cls: object) -> type[object]:
    """Validate that `model_cls` is a valid `.into(...)` target (not a Table or dict)."""
    if isinstance(model_cls, (TableMeta, TypeTableMeta)):
        raise TypeError(
            f"{model_cls.__name__} is a pg.Table/TypeTable; pass a @dataclass, NamedTuple, "
            f"or Pydantic BaseModel to .into(...)"
        )
    if not isinstance(model_cls, type) or not is_row_model_cls(model_cls):
        name = model_cls.__name__ if isinstance(model_cls, type) else type(model_cls).__name__
        raise TypeError(
            f"into() requires a @dataclass, NamedTuple, or Pydantic BaseModel, got {name}"
        )
    return model_cls

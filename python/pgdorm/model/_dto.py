from typing import Self, cast, get_args, overload

from pgdorm.model._columns import Col, ColBase
from pgdorm.model._pydantic import (
    PydanticCoreSchema,
    PydanticSchemaHandler,
    build_create_core_schema,
    build_patch_core_schema,
)
from pgdorm.model._table import Table
from pgdorm.model._types import (
    UNSET,
    DiscriminatedRootInfo,
    PgValue,
    TypeFormLike,
    UnsetType,
    fixed_variant,
)


def _discriminator_info(target: type[Table]) -> tuple[str | None, bool]:
    """Return `(discriminator_col, is_fixed_variant)` for a Table."""
    inh = target.__pg_inheritance__
    fv = fixed_variant(inh)
    if fv is not None:
        return (fv[0], True)
    if isinstance(inh, DiscriminatedRootInfo):
        return (inh.discriminator_col, False)
    return (None, False)


def _compute_create_fields(target: type[Table]) -> tuple[str, ...]:
    if target.__pg_abstract__:
        raise TypeError(f"Cannot build Create[...] for abstract mixin {target.__name__!r}")
    disc_col, is_variant = _discriminator_info(target)
    fields: list[str] = []
    for name in target.__pg_column_order__:
        c = target.__pg_columns__[name]
        if c.identity or c.generated is not None or c.server_managed:
            continue
        if c.primary_key and (c.default_sql is not None or c.default_factory is not None):
            continue
        if is_variant and name == disc_col:
            continue
        fields.append(name)
    return tuple(fields)


def _compute_patch_fields(target: type[Table]) -> tuple[str, ...]:
    if target.__pg_abstract__:
        raise TypeError(f"Cannot build Patch[...] for abstract mixin {target.__name__!r}")
    disc_col, _ = _discriminator_info(target)
    fields: list[str] = []
    for name in target.__pg_column_order__:
        c = target.__pg_columns__[name]
        if c.primary_key or c.generated is not None or c.server_managed:
            continue
        if name == disc_col:
            continue
        fields.append(name)
    return tuple(fields)


_CREATE_FIELDS_CACHE: dict[tuple[type[Table], tuple[str, ...]], tuple[str, ...]] = {}
_PATCH_META_CACHE: dict[
    tuple[type[Table], tuple[str, ...]], tuple[tuple[str, ...], dict[str, int]]
] = {}


def _create_fields_for(target: type[Table]) -> tuple[str, ...]:
    key = (target, target.__pg_column_order__)
    cached = _CREATE_FIELDS_CACHE.get(key)
    if cached is not None:
        return cached
    fields = _compute_create_fields(target)
    _CREATE_FIELDS_CACHE[key] = fields
    return fields


def _patch_meta_for(target: type[Table]) -> tuple[tuple[str, ...], dict[str, int]]:
    key = (target, target.__pg_column_order__)
    cached = _PATCH_META_CACHE.get(key)
    if cached is not None:
        return cached
    fields = _compute_patch_fields(target)
    ordinals = {name: idx for idx, name in enumerate(target.__pg_column_order__)}
    meta = (fields, ordinals)
    _PATCH_META_CACHE[key] = meta
    return meta


class Create[T: Table = Table]:
    """Derived creation DTO excluding identity/defaulted PKs, generated, and server_managed cols."""

    __slots__ = ("_fields", "_target", "_values")
    _target: type[T]
    _fields: tuple[str, ...]
    _values: dict[str, PgValue]

    def __init__(self, target: type[T], **values: PgValue) -> None:
        fields = _create_fields_for(target)
        allowed = set(fields)
        unknown = set(values) - allowed
        if unknown:
            raise AttributeError(
                f"Invalid or server-managed columns for Create[{target.__name__}]: "
                f"{sorted(unknown)}"
            )
        cleaned: dict[str, PgValue] = {}
        for name in fields:
            if name in values:
                val = values[name]
                c = target.__pg_columns__[name]
                if val is None and not c.nullable:
                    raise TypeError(
                        f"Create[{target.__name__}]: column {name!r} is NOT NULL and cannot be None"
                    )
                cleaned[name] = val
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_fields", fields)
        object.__setattr__(self, "_values", cleaned)

    @staticmethod
    def _from_validated(
        target: type[Table],
        fields: tuple[str, ...],
        values: dict[str, PgValue],
    ) -> Create[Table]:
        inst: Create[Table] = object.__new__(Create)
        object.__setattr__(inst, "_target", target)
        object.__setattr__(inst, "_fields", fields)
        object.__setattr__(inst, "_values", values)
        return inst

    @classmethod
    def of[M: Table](cls, target: type[M], **values: PgValue) -> Create[M]:
        return Create(target, **values)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: TypeFormLike, handler: PydanticSchemaHandler
    ) -> PydanticCoreSchema:
        args = get_args(source_type)
        if not args or not (isinstance(args[0], type) and issubclass(args[0], Table)):
            raise TypeError("Create must be parameterized with a pg.Table subclass: Create[T]")
        target: type[Table] = args[0]
        fields = _create_fields_for(target)
        return build_create_core_schema(
            cls,
            target,
            fields,
            handler,
            from_validated=lambda data: cls._from_validated(target, fields, data),
        )

    @property
    def target(self) -> type[T]:
        return self._target

    def to_dict(self) -> dict[str, PgValue]:
        return dict(self._values)

    def to_model(self, **overrides: PgValue | UnsetType) -> T:
        merged: dict[str, PgValue | UnsetType] = {**self._values, **overrides}
        return self._target(**merged)

    def __getattr__(self, item: str) -> PgValue | UnsetType:
        if item in self._fields:
            return self._values.get(item, UNSET)
        raise AttributeError(f"{type(self).__name__!r} has no attribute {item!r}")

    def __repr__(self) -> str:
        cols = self._target.__pg_columns__
        inner = ", ".join(
            f"{k}='<redacted>'" if cols[k].secret else f"{k}={v!r}" for k, v in self._values.items()
        )
        return f"Create[{self._target.__name__}]({inner})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Create):
            return NotImplemented
        return self._target is other._target and self._values == other._values


class Patch[T: Table = Table]:
    """3-state partial-update DTO (`UNSET` vs `None` vs falsy value) backed by a dirty bitmask."""

    __slots__ = ("_dirty_mask", "_fields", "_ordinals", "_target", "_values")
    _target: type[T]
    _fields: tuple[str, ...]
    _ordinals: dict[str, int]
    _values: dict[str, PgValue]
    _dirty_mask: int

    def __init__(self, target: type[T], **values: PgValue | UnsetType) -> None:
        fields, ordinals = _patch_meta_for(target)
        allowed = set(fields)
        unknown = set(values) - allowed
        if unknown:
            raise AttributeError(
                f"Invalid or read-only columns for Patch[{target.__name__}]: {sorted(unknown)}"
            )
        cleaned: dict[str, PgValue] = {}
        mask = 0
        for name in fields:
            if name not in values:
                continue
            val = values[name]
            if isinstance(val, UnsetType):
                continue
            c = target.__pg_columns__[name]
            if val is None and not c.nullable:
                raise TypeError(
                    f"Patch[{target.__name__}]: column {name!r} is NOT NULL and cannot be set to "
                    "None"
                )
            cleaned[name] = val
            mask |= 1 << ordinals[name]
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_fields", fields)
        object.__setattr__(self, "_ordinals", ordinals)
        object.__setattr__(self, "_values", cleaned)
        object.__setattr__(self, "_dirty_mask", mask)

    @staticmethod
    def _from_validated(
        target: type[Table],
        fields: tuple[str, ...],
        ordinals: dict[str, int],
        values: dict[str, PgValue],
    ) -> Patch[Table]:
        mask = 0
        for name in values:
            mask |= 1 << ordinals[name]
        inst: Patch[Table] = object.__new__(Patch)
        object.__setattr__(inst, "_target", target)
        object.__setattr__(inst, "_fields", fields)
        object.__setattr__(inst, "_ordinals", ordinals)
        object.__setattr__(inst, "_values", values)
        object.__setattr__(inst, "_dirty_mask", mask)
        return inst

    @classmethod
    def of[M: Table](cls, target: type[M]) -> Patch[M]:
        return Patch(target)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: TypeFormLike, handler: PydanticSchemaHandler
    ) -> PydanticCoreSchema:
        args = get_args(source_type)
        if not args or not (isinstance(args[0], type) and issubclass(args[0], Table)):
            raise TypeError("Patch must be parameterized with a pg.Table subclass: Patch[T]")
        target: type[Table] = args[0]
        fields, ordinals = _patch_meta_for(target)
        return build_patch_core_schema(
            cls,
            target,
            fields,
            handler,
            from_validated=lambda data: cls._from_validated(target, fields, ordinals, data),
        )

    @property
    def target(self) -> type[T]:
        return self._target

    @property
    def dirty_mask(self) -> int:
        return self._dirty_mask

    @overload
    def set(self, column: ColBase, value: UnsetType) -> Self: ...

    @overload
    def set[V: PgValue](self, column: Col[V], value: V | UnsetType) -> Self: ...

    def set(self, column: ColBase, value: PgValue | UnsetType) -> Self:
        if not any(id(base) == id(column.owner) for base in self._target.__mro__):
            raise TypeError(
                f"Column {column.owner.__name__}.{column.name} does not belong to "
                f"{self._target.__name__}"
            )
        if column.name not in self._fields:
            raise ValueError(
                f"Column {self._target.__name__}.{column.name} is read-only and cannot be patched"
            )
        if isinstance(value, UnsetType):
            return self
        if value is None and not column.nullable:
            raise TypeError(
                f"Patch[{self._target.__name__}]: column {column.name!r} is NOT NULL and cannot "
                "be set to None"
            )
        next_vals = dict(self._values)
        next_vals[column.name] = value
        next_mask = self._dirty_mask | (1 << self._ordinals[column.name])
        inst = object.__new__(type(self))
        object.__setattr__(inst, "_target", self._target)
        object.__setattr__(inst, "_fields", self._fields)
        object.__setattr__(inst, "_ordinals", self._ordinals)
        object.__setattr__(inst, "_values", next_vals)
        object.__setattr__(inst, "_dirty_mask", next_mask)
        return inst

    def get[V: PgValue](self, column: Col[V]) -> V | UnsetType:
        ordinal = self._ordinals.get(column.name)
        if ordinal is None or not (self._dirty_mask & (1 << ordinal)):
            return UNSET
        # typing-boundary: heterogeneous _values dict keyed by typed Col[V].name
        return cast(V, self._values[column.name])

    def dirty_fields(self) -> tuple[str, ...]:
        return tuple(
            name
            for name in self._target.__pg_column_order__
            if self._dirty_mask & (1 << self._ordinals[name])
        )

    def to_values(self) -> dict[str, PgValue]:
        return {
            name: self._values[name]
            for name in self._target.__pg_column_order__
            if self._dirty_mask & (1 << self._ordinals[name])
        }

    def __bool__(self) -> bool:
        return self._dirty_mask != 0

    def __getattr__(self, item: str) -> PgValue | UnsetType:
        if item in self._fields:
            return self._values.get(item, UNSET)
        raise AttributeError(f"{type(self).__name__!r} has no attribute {item!r}")

    def __repr__(self) -> str:
        cols = self._target.__pg_columns__
        inner = ", ".join(
            f"{k}='<redacted>'" if cols[k].secret else f"{k}={v!r}"
            for k, v in self.to_values().items()
        )
        return f"Patch[{self._target.__name__}]({inner})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Patch):
            return NotImplemented
        return (
            self._target is other._target
            and self._dirty_mask == other._dirty_mask
            and self._values == other._values
        )

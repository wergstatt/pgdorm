from collections.abc import Mapping
from enum import Enum
from typing import Self, cast, get_args
from weakref import WeakKeyDictionary

from pgdorm.model._expr import (
    UNSET,
    PgValue,
    TypeFormLike,
    UnsetType,
)
from pgdorm.model._fields import (
    Col,
    DiscriminatedRootInfo,
    PydanticCoreSchema,
    PydanticSchemaHandler,
    fixed_variant,
)
from pgdorm.model._schema._table import Table


def _discriminator_info(target: type[Table]) -> tuple[str | None, bool]:
    inh = target.__pg_inheritance__
    if (fv := fixed_variant(inh)) is not None:
        return (fv[0], True)
    if isinstance(inh, DiscriminatedRootInfo):
        return (inh.discriminator_col, False)
    return (None, False)


_CREATE_FIELDS_CACHE: WeakKeyDictionary[type[Table], tuple[tuple[str, ...], tuple[str, ...]]] = (
    WeakKeyDictionary()
)
_PATCH_META_CACHE: WeakKeyDictionary[
    type[Table], tuple[tuple[str, ...], tuple[tuple[str, ...], dict[str, int]]]
] = WeakKeyDictionary()


def _create_fields_for(target: type[Table]) -> tuple[str, ...]:
    col_order = target.__pg_column_order__
    cached = _CREATE_FIELDS_CACHE.get(target)
    if cached is not None and cached[0] == col_order:
        return cached[1]
    if target.__pg_abstract__:
        raise TypeError(f"Cannot build Create[...] for abstract mixin {target.__name__!r}")
    disc_col, is_variant = _discriminator_info(target)
    cols = target.__pg_columns__
    fields = tuple(
        name
        for name in col_order
        if not (
            (c := cols[name]).identity
            or c.generated is not None
            or c.server_managed
            or (c.primary_key and (c.default_sql is not None or c.default_factory is not None))
            or (is_variant and name == disc_col)
        )
    )
    _CREATE_FIELDS_CACHE[target] = (col_order, fields)
    return fields


def _patch_meta_for(target: type[Table]) -> tuple[tuple[str, ...], dict[str, int]]:
    col_order = target.__pg_column_order__
    cached = _PATCH_META_CACHE.get(target)
    if cached is not None and cached[0] == col_order:
        return cached[1]
    if target.__pg_abstract__:
        raise TypeError(f"Cannot build Patch[...] for abstract mixin {target.__name__!r}")
    disc_col, _ = _discriminator_info(target)
    cols = target.__pg_columns__
    fields = tuple(
        name
        for name in col_order
        if not (
            (c := cols[name]).primary_key
            or c.immutable
            or c.generated is not None
            or c.server_managed
            or name == disc_col
        )
    )
    meta = (fields, {name: idx for idx, name in enumerate(col_order)})
    _PATCH_META_CACHE[target] = (col_order, meta)
    return meta


def _clean_dto_values(
    target: type[Table],
    kind: str,
    err_label: str,
    fields: tuple[str, ...],
    values: Mapping[str, PgValue | UnsetType],
) -> dict[str, PgValue]:
    unknown = set(values) - set(fields)
    if unknown:
        raise AttributeError(
            f"Invalid or {err_label} for {kind}[{target.__name__}]: {sorted(unknown)}"
        )
    cols = target.__pg_columns__
    cleaned: dict[str, PgValue] = {}
    for name in fields:
        if name not in values or isinstance((val := values[name]), UnsetType):
            continue
        if val is None and not cols[name].nullable:
            raise TypeError(
                f"{kind}[{target.__name__}]: column {name!r} is NOT NULL and cannot be None"
            )
        cleaned[name] = val
    return cleaned


class _DtoBase[T: Table = Table]:
    __slots__ = ("_fields", "_target", "_values")
    _target: type[T]
    _fields: tuple[str, ...]
    _values: dict[str, PgValue]

    @classmethod
    def _extract_target(cls, source_type: TypeFormLike, kind: str) -> type[Table]:
        args = get_args(source_type)
        if not args or not (isinstance(args[0], type) and issubclass(args[0], Table)):
            raise TypeError(f"{kind} must be parameterized with a pg.Table subclass: {kind}[T]")
        return args[0]

    def _init_base(
        self, target: type[T], fields: tuple[str, ...], values: dict[str, PgValue]
    ) -> None:
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_fields", fields)
        object.__setattr__(self, "_values", values)

    @property
    def target(self) -> type[T]:
        return self._target

    def __getattr__(self, item: str) -> PgValue | UnsetType:
        if item in self._fields:
            return self._values.get(item, UNSET)
        raise AttributeError(f"{type(self).__name__!r} has no attribute {item!r}")

    def _format_repr(self, kind: str, values: Mapping[str, PgValue]) -> str:
        cols = self._target.__pg_columns__
        inner = ", ".join(
            f"{k}='<redacted>'" if cols[k].secret else f"{k}={v!r}" for k, v in values.items()
        )
        return f"{kind}[{self._target.__name__}]({inner})"


class Create[T: Table = Table](_DtoBase[T]):
    """Derived creation DTO excluding identity/defaulted PKs, generated, and server_managed cols."""

    __slots__ = ()
    __hash__ = None

    def __init__(self, target: type[T], **values: PgValue) -> None:
        fields = _create_fields_for(target)
        cleaned = _clean_dto_values(target, "Create", "server-managed columns", fields, values)
        self._init_base(target, fields, cleaned)

    @staticmethod
    def _from_validated(
        target: type[Table], fields: tuple[str, ...], values: dict[str, PgValue]
    ) -> Create[Table]:
        inst: Create[Table] = object.__new__(Create)
        inst._init_base(target, fields, values)
        return inst

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: TypeFormLike, handler: PydanticSchemaHandler
    ) -> PydanticCoreSchema:
        from pgdorm.model._schema._pydantic import (  # noqa: PLC0415 — optional [pydantic] extra
            build_create_core_schema,
        )

        target = cls._extract_target(source_type, "Create")
        fields = _create_fields_for(target)
        return build_create_core_schema(
            cls,
            target,
            fields,
            handler,
            from_validated=lambda data: cls._from_validated(target, fields, data),
        )

    def to_dict(self) -> dict[str, PgValue]:
        return dict(self._values)

    def to_model(self, **overrides: PgValue | UnsetType) -> T:
        merged: dict[str, PgValue | UnsetType] = {**self._values, **overrides}
        inh = self._target.__pg_inheritance__
        if (
            isinstance(inh, DiscriminatedRootInfo)
            and isinstance(disc_val := merged.get(inh.discriminator_col), Enum)
            and (var_cls := self._target.__pg_variants__.get(disc_val)) is not None
        ):
            return var_cls(  # ty: ignore[invalid-explicit-return]
                **{k: v for k, v in merged.items() if k in var_cls.__pg_columns__}
            )
        return self._target(**merged)

    def __repr__(self) -> str:
        return self._format_repr("Create", self._values)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Create):
            return NotImplemented
        return self._target is other._target and self._values == other._values


class Patch[T: Table = Table](_DtoBase[T]):
    """3-state partial-update DTO (`UNSET` vs `None` vs falsy value) backed by a dirty bitmask."""

    __slots__ = ("_dirty_mask", "_ordinals")
    __hash__ = None
    _ordinals: dict[str, int]
    _dirty_mask: int

    def __init__(self, target: type[T], **values: PgValue | UnsetType) -> None:
        fields, ordinals = _patch_meta_for(target)
        cleaned = _clean_dto_values(target, "Patch", "read-only columns", fields, values)
        self._init_patch(target, fields, ordinals, cleaned)

    def _init_patch(
        self,
        target: type[T],
        fields: tuple[str, ...],
        ordinals: dict[str, int],
        values: dict[str, PgValue],
        mask: int | None = None,
    ) -> None:
        if mask is None:
            mask = 0
            for name in values:
                mask |= 1 << ordinals[name]
        self._init_base(target, fields, values)
        object.__setattr__(self, "_ordinals", ordinals)
        object.__setattr__(self, "_dirty_mask", mask)

    @staticmethod
    def _from_validated(
        target: type[Table],
        fields: tuple[str, ...],
        ordinals: dict[str, int],
        values: dict[str, PgValue],
        mask: int | None = None,
    ) -> Patch[Table]:
        inst: Patch[Table] = object.__new__(Patch)
        inst._init_patch(target, fields, ordinals, values, mask)
        return inst

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: TypeFormLike, handler: PydanticSchemaHandler
    ) -> PydanticCoreSchema:
        from pgdorm.model._schema._pydantic import (  # noqa: PLC0415 — optional [pydantic] extra
            build_patch_core_schema,
        )

        target = cls._extract_target(source_type, "Patch")
        fields, ordinals = _patch_meta_for(target)
        return build_patch_core_schema(
            cls,
            target,
            fields,
            handler,
            from_validated=lambda data: cls._from_validated(target, fields, ordinals, data),
        )

    @property
    def dirty_mask(self) -> int:
        return self._dirty_mask

    def set[V](self, column: Col[V], value: V | UnsetType) -> Self:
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
        # typing-boundary: unbounded Col[V] value stored in heterogeneous _values dict
        next_vals = {**self._values, column.name: value}
        mask = self._dirty_mask | (1 << self._ordinals[column.name])
        return self._from_validated(  # ty: ignore[invalid-explicit-return]
            self._target,
            self._fields,
            self._ordinals,
            next_vals,  # ty: ignore[invalid-argument-type]
            mask,
        )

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

    def to_dict(self) -> dict[str, PgValue]:
        return {name: self._values[name] for name in self.dirty_fields()}

    def __bool__(self) -> bool:
        return self._dirty_mask != 0

    def __repr__(self) -> str:
        return self._format_repr("Patch", self.to_dict())

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Patch):
            return NotImplemented
        return (
            self._target is other._target
            and self._dirty_mask == other._dirty_mask
            and self._values == other._values
        )

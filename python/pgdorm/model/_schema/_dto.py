"""Typed `Create[T]` and `Patch[T]` DTO wrappers with secret redaction and Pydantic hooks."""

import sys
from typing import ClassVar, cast, get_args, get_origin

from pgdorm.model._expr import UNSET, UnsetType, _SchemaHandlerProto
from pgdorm.model._fields import ColBase
from pgdorm.model._schema._dto_cache import create_fields_for as _create_fields_for
from pgdorm.model._schema._dto_cache import patch_meta_for as _patch_meta_for
from pgdorm.model._schema._meta import Table


def _is_unset_value(v: object) -> bool:
    if v is UNSET:
        return True
    if "pydantic_core" not in sys.modules:
        return False
    from pydantic_core import MISSING  # noqa: PLC0415

    return v is MISSING


class Create[T: Table = Table]:
    """Typed creation DTO (`pg.Create(Guest, email=...)` / `pg.Create[Guest]`)."""

    __slots__ = ("_target", "_values")
    _target: type[T]
    _values: dict[str, object]

    def __init__(self, target: type[T], /, **values: object) -> None:
        allowed = _create_fields_for(target)
        cols = target.__pg_meta__.columns
        stored: dict[str, object] = {}
        for k, v in values.items():
            if k not in allowed:
                raise AttributeError(
                    f"Invalid or server-managed field {k!r} for Create[{target.__name__}]."
                )
            if _is_unset_value(v):
                continue
            col = cols[k]
            if v is None and not col.nullable:
                raise TypeError(f"Column {k!r} on {target.__name__} is NOT NULL.")
            stored[k] = col._validate_col_value(v)
        self._target = target
        self._values = stored

    @property
    def target(self) -> type[T]:
        return self._target

    def to_dict(self) -> dict[str, object]:
        return dict(self._values)

    def to_model(self, **overrides: object) -> T:
        merged = {
            **self._values,
            **{k: v for k, v in overrides.items() if not _is_unset_value(v)},
        }
        target = self._target
        meta = target.__pg_meta__
        if meta.inheritance is not None and meta.variants and meta.sti_root is None:
            disc_val = merged.get(meta.inheritance.discriminator_col)
            if disc_val in meta.variants:
                inst = meta.variants[disc_val](**merged)
                assert isinstance(inst, target)
                return inst
        return target(**merged)

    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        allowed = _create_fields_for(self._target)
        if name in allowed:
            return self._values.get(name, UNSET)
        raise AttributeError(f"Create[{self._target.__name__}] has no field {name!r}")

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Create):
            return self._target is other._target and self._values == other._values
        return NotImplemented

    __hash__: ClassVar[None] = None

    def __repr__(self) -> str:
        cols = self._target.__pg_meta__.columns
        parts: list[str] = []
        for k, v in self._values.items():
            shown = "'<redacted>'" if (cols[k].secret and v is not None) else repr(v)
            parts.append(f"{k}={shown}")
        return f"Create[{self._target.__name__}]({', '.join(parts)})"

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: object, handler: _SchemaHandlerProto
    ) -> object:
        origin = get_origin(source_type)
        args = get_args(source_type)
        if origin is None or len(args) != 1:
            raise TypeError("Create must be parameterized as Create[T] for Pydantic validation.")
        target = args[0]
        from pgdorm.model._schema._pydantic import build_create_core_schema  # noqa: PLC0415

        return build_create_core_schema(
            cls,
            target,
            handler,
            lambda data: cls(target, **data),
        )


class Patch[T: Table = Table]:
    """Typed partial-update DTO (`pg.Patch(Guest).set(Guest.first_name, 'Ada')`)."""

    __slots__ = ("_dirty_mask", "_target", "_values")
    _target: type[T]
    _values: dict[str, object]
    _dirty_mask: int

    def __init__(self, target: type[T], /, **values: object) -> None:
        writable, bits = _patch_meta_for(target)
        cols = target.__pg_meta__.columns
        stored: dict[str, object] = {}
        mask = 0
        for k, v in values.items():
            if k not in writable:
                raise AttributeError(
                    f"Invalid or read-only field {k!r} for Patch[{target.__name__}]."
                )
            if _is_unset_value(v):
                continue
            col = cols[k]
            if v is None and not col.nullable:
                raise TypeError(f"Column {k!r} on {target.__name__} is NOT NULL.")
            stored[k] = col._validate_col_value(v)
            mask |= bits[k]
        self._target = target
        self._values = stored
        self._dirty_mask = mask

    @property
    def target(self) -> type[T]:
        return self._target

    @property
    def dirty_mask(self) -> int:
        return self._dirty_mask

    def dirty_fields(self) -> tuple[str, ...]:
        return tuple(c for c in self._target.__pg_meta__.column_order if c in self._values)

    def get[V](self, col: ColBase[V]) -> V | UnsetType:
        self._check_col_belongs(col)
        # typing-boundary: _values stores validated values keyed by ColBase[V].name
        return cast("V | UnsetType", self._values.get(col.name, UNSET))

    def set[V](self, col: ColBase[V], value: V | UnsetType) -> Patch[T]:
        self._check_col_belongs(col)
        writable, bits = _patch_meta_for(self._target)
        if col.name not in writable:
            raise ValueError(
                f"Column {col.name!r} on {self._target.__name__} is read-only/immutable."
            )
        if _is_unset_value(value):
            return self
        if value is None and not col.nullable:
            raise TypeError(f"Column {col.name!r} on {self._target.__name__} is NOT NULL.")
        validated = self._target.__pg_meta__.columns[col.name]._validate_col_value(value)
        clone: Patch[T] = Patch.__new__(Patch)
        clone._target = self._target
        clone._values = {**self._values, col.name: validated}
        clone._dirty_mask = self._dirty_mask | bits[col.name]
        return clone

    def _check_col_belongs(self, col: ColBase) -> None:
        if not isinstance(col, ColBase):
            raise TypeError(f"Expected Col descriptor, got {type(col).__name__}")
        owner = col.owner
        if owner is not self._target and not (
            isinstance(owner, type) and issubclass(self._target, owner)
        ):
            raise TypeError(f"Column {col.name!r} does not belong to {self._target.__name__}.")

    def to_dict(self) -> dict[str, object]:
        return dict(self._values)

    def __bool__(self) -> bool:
        return bool(self._values)

    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        writable, _ = _patch_meta_for(self._target)
        if name in writable:
            return self._values.get(name, UNSET)
        raise AttributeError(f"Patch[{self._target.__name__}] has no field {name!r}")

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Patch):
            return self._target is other._target and self._values == other._values
        return NotImplemented

    __hash__: ClassVar[None] = None

    def _accepts_target(self, _row: T) -> None:
        raise NotImplementedError

    def __repr__(self) -> str:
        cols = self._target.__pg_meta__.columns
        parts: list[str] = []
        for k, v in self._values.items():
            shown = "'<redacted>'" if (cols[k].secret and v is not None) else repr(v)
            parts.append(f"{k}={shown}")
        return f"Patch[{self._target.__name__}]({', '.join(parts)})"

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: object, handler: _SchemaHandlerProto
    ) -> object:
        origin = get_origin(source_type)
        args = get_args(source_type)
        if origin is None or len(args) != 1:
            raise TypeError("Patch must be parameterized as Patch[T] for Pydantic validation.")
        target = args[0]
        from pgdorm.model._schema._pydantic import build_patch_core_schema  # noqa: PLC0415

        return build_patch_core_schema(
            cls,
            target,
            handler,
            lambda data: cls(target, **data),
        )

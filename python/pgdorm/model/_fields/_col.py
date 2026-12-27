"""Column descriptors (`ColBase`, `Col[T]`, `BoundCol[OwnerT, T]`) and FK metadata."""

import weakref
from dataclasses import dataclass, field
from typing import Any, overload

from pgdorm.enums import DeferMode, GeneratedMode, OnDelete
from pgdorm.model._expr import (
    AliasedExpr,
    Assign,
    ColNode,
    Expr,
    ExprBase,
    ExprNode,
    ParamRefBase,
    PgType,
    QueryBuildError,
    ResolvedType,
    SchemaLintError,
    SlotBinder,
    UnsetType,
    _FieldSpec,
)

type _AnyCol = Any  # typing-boundary: unparameterized ColBase default for invariant Expr[T]


@dataclass(frozen=True, kw_only=True, slots=True)
class FkOptions:
    """Optional foreign-key tuning knobs (auto-index creation and PG 18 NOT ENFORCED)."""

    auto_index: bool = True
    enforced: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.auto_index, bool):
            raise TypeError(f"FkOptions(auto_index=...) must be a bool, got {self.auto_index!r}")
        if not isinstance(self.enforced, bool):
            raise TypeError(f"FkOptions(enforced=...) must be a bool, got {self.enforced!r}")


@dataclass(frozen=True, kw_only=True, slots=True)
class FkRef:
    """Attached single-column foreign-key target metadata on a `Col`."""

    ref_schema: str | None
    ref_table: str
    ref_column: str
    on_delete: OnDelete = OnDelete.RESTRICT
    deferrable: bool = False
    initially_deferred: bool = False
    auto_index: bool = True
    enforced: bool = True
    ref_owner: object = field(default=None, repr=False, compare=False)
    _ref_owner_weak: weakref.ref[object] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        owner = self.ref_owner
        if owner is not None:
            try:
                object.__setattr__(self, "_ref_owner_weak", weakref.ref(owner))
                object.__setattr__(self, "ref_owner", None)
            except TypeError:
                pass

    def __getattribute__(self, name: str) -> object:
        if name == "ref_owner":
            w = object.__getattribute__(self, "_ref_owner_weak")
            if w is not None:
                return w()
        return object.__getattribute__(self, name)

    @property
    def defer(self) -> DeferMode:
        if not self.deferrable:
            return DeferMode.NOT_DEFERRABLE
        return DeferMode.DEFERRED if self.initially_deferred else DeferMode.IMMEDIATE


@dataclass(frozen=True, kw_only=True, slots=True)
class GeneratedSpec:
    """Metadata attached to a `pg.generated()` column after `__generated__()` resolves."""

    mode: GeneratedMode
    expr_sql: str
    expr: ExprNode | None = None

    @property
    def stored(self) -> bool:
        return self.mode is GeneratedMode.STORED


class SetNull:
    """PG 15+ column-list `ON DELETE SET NULL (col1, ...)` action for composite FKs."""

    __slots__ = ("columns",)
    columns: tuple[ColBase, ...]

    def __init__(self, *columns: ColBase) -> None:
        if not columns:
            raise SchemaLintError("pg.SetNull(...) requires at least one column.")
        for c in columns:
            if not isinstance(c, ColBase):
                raise TypeError(f"pg.SetNull(...) expects Col descriptors, got {type(c).__name__}")
        self.columns = columns


class ColBase[T = _AnyCol](Expr[T]):
    """Runtime column descriptor on a `Table` or `TypeTable`."""

    __slots__ = (
        "_bit",
        "_slot_name",
        "allows_infinity",
        "collation",
        "comment",
        "default",
        "default_factory",
        "default_sql",
        "discriminator",
        "enum_type",
        "extension",
        "fk",
        "generated",
        "identity",
        "immutable",
        "index",
        "is_created_at",
        "is_discriminator",
        "is_jsonb",
        "is_logical_fk",
        "is_pg_interval",
        "is_public_id",
        "is_system",
        "is_updated_at",
        "max_length",
        "name",
        "nullable",
        "nulls",
        "owner",
        "partition_key",
        "pg_type",
        "primary_key",
        "py_type",
        "secret",
        "self_fk",
        "server_managed",
        "table_alias",
        "type_decorator",
        "unique",
        "updated_at_ignore",
    )

    def __init__(
        self,
        *,
        name: str,
        resolved: ResolvedType,
        owner: type[object],
        spec: _FieldSpec,
        table_alias: str | None = None,
        is_system: bool = False,
    ) -> None:
        self.name = name
        self.owner = owner
        self.table_alias = table_alias
        self.pg_type = resolved.pg_type
        self._pg_type = resolved.pg_type
        self._is_null_lit = False
        self._slot_binders: tuple[tuple[str, SlotBinder], ...] = ()
        self.py_type = resolved.py_type
        self.nullable = resolved.nullable
        self.allows_infinity = resolved.allows_infinity
        self.max_length = resolved.max_length
        self.enum_type = resolved.enum_type
        self.type_decorator = resolved.type_decorator
        self.collation = resolved.collation
        self.extension = resolved.extension
        self.primary_key = spec.primary_key
        self.identity = spec.identity
        self.unique = spec.unique
        self.nulls = spec.nulls
        self.index = spec.index
        self.default = spec.default
        self.default_factory = spec.default_factory
        self.default_sql = spec.default_sql
        self.server_managed = spec.server_managed
        self.immutable = spec.immutable or spec.primary_key or spec.is_public_id
        self.secret = spec.secret
        self.comment = spec.comment
        self.partition_key = spec.is_partition_key
        self.is_created_at = spec.is_created_at
        self.is_updated_at = spec.is_updated_at
        self.updated_at_ignore = spec.updated_at_ignore
        self.is_public_id = spec.is_public_id
        self.is_jsonb = spec.is_jsonb
        self.is_logical_fk = spec.is_logical_fk
        self.is_pg_interval = resolved.pg_type == "interval"
        self.discriminator: object = spec.discriminator_target
        self.is_discriminator = spec.discriminator_target is not None
        self.is_system = is_system
        self.fk: FkRef | None = None
        self.self_fk: _FieldSpec | None = spec if spec.is_self_fk else None
        self.generated: GeneratedSpec | None = None
        self._slot_name = f"_col_{name}"
        self._bit = 0
        self._node: ExprNode = self._as_expr_node()

    __hash__ = object.__hash__

    @property
    def qualifier(self) -> str:
        if self.table_alias is not None:
            return self.table_alias
        return str(getattr(self.owner, "__pg_table__", ""))

    @property
    def pg_type_info(self) -> PgType:
        return PgType.parse(self.pg_type)

    def _as_expr_node(self) -> ExprNode:
        schema = (
            None if self.table_alias is not None else getattr(self.owner, "__pg_schema__", None)
        )
        return ColNode(
            table=self.qualifier or None,
            schema=schema,
            name=self.name,
            pg_type=self.pg_type,
            is_system=self.is_system,
        )

    def _col_slot_binder(self) -> SlotBinder | None:
        return SlotBinder.from_col(self)

    def _bind_value(self, value: object) -> object:
        if value is None:
            return None
        bind_fn = getattr(self.type_decorator, "process_bind_param", None)
        if callable(bind_fn):
            return bind_fn(value)
        return value

    def _validate_col_value(self, value: object) -> object:
        if isinstance(value, (ParamRefBase, ExprBase)):
            return value
        if value is None:
            if not self.nullable and self.is_jsonb:
                val_fn = getattr(self.type_decorator, "validate_value", None)
                if callable(val_fn):
                    return val_fn(value)
            return None
        val_fn = getattr(self.type_decorator, "validate_value", None)
        if callable(val_fn):
            return val_fn(value)
        return value

    def for_alias(self, alias_name: str) -> ColBase[T]:
        clone = ColBase.__new__(type(self))
        for slot in (*Expr.__slots__, *ColBase.__slots__):
            setattr(clone, slot, getattr(self, slot))
        clone.table_alias = alias_name
        clone._node = clone._as_expr_node()
        return clone

    def alias(self, name: str) -> AliasedExpr[T]:
        if not isinstance(name, str) or not name.strip():
            raise QueryBuildError("Expression alias must be a non-empty alias string")
        return AliasedExpr(
            self._as_expr_node(),
            alias_name=name,
            pg_type=self._pg_type,
            slot_binders=self._slot_binders,
        )

    @overload
    def to[V](
        self: ColBase[V | None], value: V | Expr[V] | Expr[V | None] | UnsetType | None
    ) -> Assign[_AnyCol]: ...
    @overload
    def to(self, value: T | Expr[T] | UnsetType) -> Assign[_AnyCol]: ...
    def to(self, value: object) -> Assign[_AnyCol]:
        return Assign(col=self, value=value)

    def __repr__(self) -> str:
        return f"<Col {self.qualifier}.{self.name}: {self.pg_type}>"

    def __get__(self, instance: object, owner: object = None) -> object:
        if instance is None:
            return self
        return getattr(instance, self._slot_name, None)

    def __set__(self, instance: object, value: object) -> None:
        if self.generated is not None:
            raise ValueError(f"Cannot manually assign generated column {self.name!r}")
        validated = self._validate_col_value(value)
        object.__setattr__(instance, self._slot_name, validated)
        bit = self._bit
        if bit:
            supplied = getattr(instance, "_pg_supplied_mask", 0)
            omitted = getattr(instance, "_pg_omitted_mask", 0)
            object.__setattr__(instance, "_pg_supplied_mask", supplied | bit)
            object.__setattr__(instance, "_pg_omitted_mask", omitted & ~bit)


class Col[T](ColBase[T]):
    """Typed column descriptor (`col: Col[str] = pg.col(...)`)."""

    __slots__ = ()

    @overload
    def __get__[OwnerT](self, instance: None, owner: type[OwnerT]) -> BoundCol[OwnerT, T]: ...
    @overload
    def __get__(self, instance: object, owner: object = None) -> T: ...
    def __get__(self, instance: object, owner: object = None) -> object:
        if instance is None:
            return self
        return getattr(instance, self._slot_name, None)

    def alias(self, name: str) -> AliasedExpr[T]:
        return super().alias(name)


class BoundCol[OwnerT, T](Col[T]):
    """Owner-bound column descriptor preserving `OwnerT` for typed `Assign[OwnerT]`."""

    __slots__ = ()

    @overload
    def to[V](
        self: BoundCol[OwnerT, V | None], value: V | Expr[V] | Expr[V | None] | UnsetType | None
    ) -> Assign[OwnerT]: ...
    @overload
    def to(self, value: T | Expr[T] | UnsetType) -> Assign[OwnerT]: ...
    def to(self, value: object) -> Assign[OwnerT]:
        return Assign(col=self, value=value)


__all__ = [
    "BoundCol",
    "Col",
    "ColBase",
    "FkOptions",
    "FkRef",
    "GeneratedSpec",
    "SetNull",
]

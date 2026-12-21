"""Table instance slot init/equality/repr, RLS config, abstract base lookup, and class linting."""

from collections.abc import Callable, Mapping
from enum import Enum

from pgdorm.model._expr import (
    UNSET,
    Expr,
    ExprBase,
    ParamRefBase,
    PgValue,
    SchemaLintError,
    TableRef,
    UnsetType,
    _DataclassJsonbAdapter,
    _JsonbTypeAdapter,
    coerce_bool_predicate,
)
from pgdorm.model._fields import (
    Check,
    ColBase,
    DiscriminatedRootInfo,
    Exclude,
    ExternalPartition,
    ForeignKey,
    Index,
    InheritanceInfo,
    PartitionBy,
    Policy,
    StiVariantInfo,
    TableIrSpec,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
    build_table_ir_spec,
    fixed_variant,
)
from pgdorm.model._rules import InheritanceTableCls, build_inheritance_checks

type TableFilter = Callable[[TableRef], Expr[bool] | None]


def _bind_default_filter(fn: Callable[..., object]) -> TableFilter:
    def _call(target: TableRef) -> Expr[bool] | None:
        res = fn(target)
        if res is None:
            return None
        try:
            # typing-boundary: runtime validation of user-defined __default_filter__ return value
            return coerce_bool_predicate(res, context=f"{target.__name__}.__default_filter__")  # ty: ignore[invalid-argument-type]
        except TypeError as exc:
            raise SchemaLintError(
                f"{target.__name__}: __default_filter__ must return "
                f"pg.Expr[bool] | pg.Col[bool] | None, got {type(res).__name__}"
            ) from exc

    return _call


def _iter_table_bases(
    mro: tuple[type[object], ...],
    table_base: type[object],
    *,
    abstract: bool,
    reverse: bool = False,
) -> list[type[object]]:
    seq = reversed(mro[1:]) if reverse else mro[1:]
    return [
        b
        for b in seq
        if issubclass(b, table_base)
        and b is not table_base
        and bool(getattr(b, "__pg_abstract__", False)) is abstract
    ]


def find_abstract_schema(mro: tuple[type, ...], table_base: type) -> str | None:
    return next(
        (
            sch
            for b in _iter_table_bases(mro, table_base, abstract=True)
            if (sch := getattr(b, "__pg_schema__", None)) is not None
        ),
        None,
    )


def extract_rls_kwargs(cls_name: str, kwargs: dict[str, object]) -> tuple[bool | None, bool | None]:
    raw_rls = kwargs.pop("rls", None)
    raw_force = kwargs.pop("force_rls", None)
    if raw_rls is not None and not isinstance(raw_rls, bool):
        raise TypeError(f"{cls_name}: `rls=` must be a bool, got {type(raw_rls).__name__}.")
    if raw_force is not None and not isinstance(raw_force, bool):
        raise TypeError(f"{cls_name}: `force_rls=` must be a bool, got {type(raw_force).__name__}.")
    return raw_rls, raw_force


def _find_abstract_rls(mro: tuple[type, ...], table_base: type) -> tuple[bool, bool]:
    for b in _iter_table_bases(mro, table_base, abstract=True):
        if getattr(b, "__pg_rls_enabled__", False):
            return True, bool(getattr(b, "__pg_rls_forced__", True))
    return False, False


def configure_abstract_rls[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    mro: tuple[type, ...],
    table_base: type,
    *,
    rls: bool | None,
    force_rls: bool | None,
) -> None:
    inherited_enabled, inherited_forced = _find_abstract_rls(mro, table_base)
    enabled = rls if rls is not None else inherited_enabled
    if not enabled:
        if force_rls is True:
            raise SchemaLintError(
                f"{cls.__name__}: `force_rls=True` requires `rls=True` (or at least one pg.Policy)."
            )
        cls.__pg_rls_enabled__, cls.__pg_rls_forced__ = False, False
        return
    cls.__pg_rls_enabled__ = True
    cls.__pg_rls_forced__ = (
        force_rls
        if force_rls is not None
        else (inherited_forced if rls is None and inherited_enabled else True)
    )


def _reject_unsupported_rls_target(
    cls_name: str,
    *,
    wants_rls: bool,
    sti_root: type[object] | None,
    read_only: bool,
    is_temp: bool,
) -> bool:
    """Return True when the table is an STI/read_only/temp target (raising if RLS requested)."""
    if sti_root is not None:
        if wants_rls:
            raise SchemaLintError(
                f"STI variant {cls_name!r} cannot enable RLS or declare pg.Policy; "
                f"declare RLS policies on STI root {sti_root.__name__!r}."
            )
        return True
    if read_only or is_temp:
        if wants_rls:
            kind = "read_only=True" if read_only else "temp"
            raise SchemaLintError(
                f"{cls_name}: {kind} tables cannot enable RLS or declare pg.Policy."
            )
        return True
    return False


def configure_table_rls[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    mro: tuple[type, ...],
    table_base: type,
    *,
    rls: bool | None,
    force_rls: bool | None,
    sti_root: type[object] | None,
    read_only: bool,
) -> None:
    has_policies = bool(cls.__pg_resolved_policies__)
    wants_rls = has_policies or rls is True or force_rls is True
    if _reject_unsupported_rls_target(
        cls.__name__,
        wants_rls=wants_rls,
        sti_root=sti_root,
        read_only=read_only,
        is_temp=cls.__pg_temp_mode__ is not None,
    ):
        return
    if has_policies and rls is False:
        raise SchemaLintError(
            f"{cls.__name__}: cannot set `rls=False` on a table declaring pg.Policy(...)."
        )
    inherited_enabled, _ = _find_abstract_rls(mro, table_base)
    configure_abstract_rls(
        cls,
        mro,
        table_base,
        rls=True if has_policies and not inherited_enabled else rls,
        force_rls=force_rls,
    )
    if cls.__pg_rls_enabled__ and not has_policies:
        raise SchemaLintError(
            f"{cls.__name__}: RLS is enabled (`rls=True`/`force_rls=True`) but resolved 0 "
            "pg.Policy entries; declare at least one pg.Policy inside "
            "`@classmethod def __policies__(cls) -> tuple[pg.Policy, ...]`."
        )


def find_concrete_parent[T](mro: tuple[type, ...], table_base: type[T]) -> type[T] | None:
    # typing-boundary: _iter_table_bases filters by issubclass(b, table_base)
    return next(iter(_iter_table_bases(mro, table_base, abstract=False)), None)  # ty: ignore[invalid-explicit-return]


def collect_default_filters(
    cls_name: str,
    mro: tuple[type, ...],
    table_base: type,
) -> tuple[TableFilter, ...]:
    collected: list[TableFilter] = []
    for base in reversed(mro):
        if (
            not issubclass(base, table_base)
            or base is table_base
            or "__default_filter__" not in base.__dict__
        ):
            continue
        raw = base.__dict__.get("__default_filter__")
        if raw is None:
            continue
        if not isinstance(raw, classmethod):
            raise SchemaLintError(
                f"{cls_name}: `__default_filter__` must be a "
                "`@classmethod def __default_filter__(cls) -> pg.Expr[bool]`."
            )
        collected.append(_bind_default_filter(raw.__func__))
    return tuple(collected)


def validate_default_filters(cls: TableRef, filters: tuple[TableFilter, ...]) -> None:
    for fn in filters:
        fn(cls)


def format_table_repr(
    inst: object, columns: Mapping[str, ColBase], column_order: tuple[str, ...]
) -> str:
    fields = ", ".join(
        f"{n}='<redacted>'" if columns[n].secret else f"{n}={getattr(inst, columns[n].slot_name)!r}"
        for n in column_order
    )
    return f"{type(inst).__name__}({fields})"


def equal_table_instances(
    left: object,
    right: object,
    columns: Mapping[str, ColBase],
    column_order: tuple[str, ...],
) -> bool:
    return all(
        getattr(left, columns[n].slot_name) == getattr(right, columns[n].slot_name)
        for n in column_order
    )


def find_sti_root_in_mro[T](
    cls_name: str,
    mro: tuple[type[object], ...],
    table_base: type[T],
    variant: Enum | PgValue,
) -> tuple[type[T], DiscriminatedRootInfo]:
    for base in _iter_table_bases(mro, table_base, abstract=False):
        inh: object = getattr(base, "__pg_inheritance__", None)
        root: type[T] = inh.root if isinstance(inh, StiVariantInfo) else base  # ty: ignore[invalid-assignment]
        if isinstance(root_inh := getattr(root, "__pg_inheritance__", None), DiscriminatedRootInfo):
            return root, root_inh
    raise SchemaLintError(
        f"{cls_name}(variant={variant!r}) must inherit from a Table "
        "declaring a TypeTable-backed `pg.discriminator(...)` column"
    )


def _apply_fixed_variant[T](
    cls_name: str, inheritance: InheritanceInfo[T], kwargs: dict[str, PgValue | UnsetType]
) -> None:
    if (fv := fixed_variant(inheritance)) is None:
        return
    disc_col, expected = fv
    if disc_col in kwargs and kwargs[disc_col] != expected:
        raise ValueError(f"{cls_name}() requires {disc_col}={expected!r}, got {kwargs[disc_col]!r}")
    kwargs[disc_col] = expected


def _validate_col_value(c: ColBase, value: object) -> object:
    if (
        isinstance(c.type_decorator, (_JsonbTypeAdapter, _DataclassJsonbAdapter))
        and not isinstance(value, (ParamRefBase, ExprBase))
        and (value is not None or not c.nullable)
    ):
        return c.type_decorator.validate_value(value)
    return value


def _assign_col_value(
    inst: object,
    cls_name: str,
    c: ColBase,
    kwargs: dict[str, PgValue | UnsetType],
) -> bool:
    """Assign one column slot on `inst`; return True if omitted (server-populated)."""
    name = c.name
    if getattr(type(inst), c.slot_name) is None:
        if name in kwargs and kwargs[name] is not UNSET:
            raise TypeError(
                f"Cannot set variant-only column {name!r} on STI root {cls_name}(); "
                "instantiate the concrete variant subclass instead."
            )
        return False
    if name in kwargs and kwargs[name] is not UNSET:
        if c.generated is not None:
            raise ValueError(f"Cannot manually assign generated column {name!r}")
        object.__setattr__(inst, c.slot_name, _validate_col_value(c, kwargs[name]))
        return False
    if c.default_factory is not None:
        object.__setattr__(inst, c.slot_name, _validate_col_value(c, c.default_factory()))
        return False
    if c.default is not UNSET:
        object.__setattr__(inst, c.slot_name, _validate_col_value(c, c.default))
        return False
    if c.identity or c.default_sql is not None or c.generated is not None or c.server_managed:
        object.__setattr__(inst, c.slot_name, None)
        return True
    raise TypeError(f"{cls_name}() missing required argument: {name!r}")


def init_table_instance[T](
    inst: object,
    cls_name: str,
    columns: Mapping[str, ColBase],
    column_order: tuple[str, ...],
    inheritance: InheritanceInfo[T],
    kwargs: dict[str, PgValue | UnsetType],
) -> None:
    unknown = [k for k in kwargs if k not in columns]
    if unknown:
        bad = ", ".join(repr(k) for k in sorted(unknown))
        raise TypeError(f"{cls_name}() got unexpected keyword argument(s): {bad}")
    _apply_fixed_variant(cls_name, inheritance, kwargs)
    omitted_mask = 0
    for idx, name in enumerate(column_order):
        if _assign_col_value(inst, cls_name, columns[name], kwargs):
            omitted_mask |= 1 << idx
    object.__setattr__(inst, "_pg_omitted_mask", omitted_mask)
    object.__setattr__(inst, "_pg_xmin", None)


def build_table_ir_spec_checked[T](
    cls: InheritanceTableCls,
    *,
    is_abstract: bool,
    is_read_only: bool,
    inheritance: InheritanceInfo[T],
) -> TableIrSpec:
    if is_abstract:
        raise TypeError(f"Cannot create database table for abstract mixin {cls.__name__!r}")
    if is_read_only:
        msg = f"Cannot emit DDL for read_only=True table {cls.__name__!r} ({cls.__pg_table__!r})"
        raise SchemaLintError(msg)
    disc_col = (
        inheritance.discriminator_col if isinstance(inheritance, DiscriminatedRootInfo) else None
    )
    return build_table_ir_spec(cls, disc_col, build_inheritance_checks(cls))


_TABLE_CONSTRAINT_TYPES = (
    Unique,
    Index,
    Check,
    ForeignKey,
    TemporalForeignKey,
    TemporalUnique,
    Exclude,
    PartitionBy,
    ExternalPartition,
    Policy,
)


def _find_bare_constraint(val: object) -> type | None:
    if isinstance(val, _TABLE_CONSTRAINT_TYPES):
        return type(val)
    if isinstance(val, (tuple, list)):
        for item in val:
            if isinstance(item, _TABLE_CONSTRAINT_TYPES):
                return type(item)
    return None


def validate_table_class_attrs(cls_name: str, cls_dict: Mapping[str, object]) -> None:
    """Reject `__indexes__`, `__checks__`, and bare class-attribute constraint declarations."""
    if "__indexes__" in cls_dict:
        raise SchemaLintError(
            f"{cls_name}: `__indexes__` is not supported; declare indexes inside "
            "`@classmethod def __constraints__(cls) -> tuple[pg.TableConstraint, ...]`."
        )
    if "__checks__" in cls_dict:
        raise SchemaLintError(
            f"{cls_name}: `__checks__` is not supported; declare check constraints inside "
            "`@classmethod def __constraints__(cls) -> tuple[pg.TableConstraint, ...]`."
        )
    for attr_name, val in cls_dict.items():
        if attr_name in (
            "__constraints__",
            "__policies__",
            "__preserved_constraints__",
        ) or attr_name.startswith("__pg_"):
            continue
        if (bad_type := _find_bare_constraint(val)) is not None:
            hook = (
                "`@classmethod def __policies__(cls) -> tuple[pg.Policy, ...]`"
                if bad_type is Policy
                else "`@classmethod def __constraints__(cls) -> tuple[pg.TableConstraint, ...]`"
            )
            raise SchemaLintError(
                f"{cls_name}.{attr_name}: {bad_type.__name__} cannot be assigned as a class "
                f"attribute; return it from {hook}."
            )

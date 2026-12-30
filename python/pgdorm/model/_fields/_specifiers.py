"""PEP 681 column field specifiers (`pk`, `col`, `fk`, `self_fk`, `logical_fk`, ...)."""

from collections.abc import Callable, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, overload
from uuid import UUID

from pgdorm.enums import DeferMode, GeneratedMode, OnDelete, PartitionStrategy, UniqueNulls
from pgdorm.model._expr import (
    UNSET,
    ColNode,
    ExcludedNode,
    ExistsNode,
    ExprBase,
    ExprNode,
    FilterNode,
    FuncNode,
    InSubqueryNode,
    OldNewNode,
    ParamNode,
    ParamRefBase,
    ResolvedType,
    SchemaLintError,
    ServerDefault,
    SubqueryNode,
    Tid,
    UnsetType,
    WindowNode,
    _DefaultExpr,
    _FieldSpec,
    to_ddl_sql,
    try_table_meta,
    validate_comment,
)
from pgdorm.model._fields._col import Col, ColBase, FkOptions

type _FieldReturn = Any  # typing-boundary: PEP 681 dataclass_transform field specifier return


def _parse_unique_arg(unique: bool | UniqueNulls) -> tuple[bool, UniqueNulls | None]:
    if isinstance(unique, bool):
        return unique, None
    if isinstance(unique, UniqueNulls):
        return True, unique
    raise TypeError(f"unique must be bool or UniqueNulls, got {type(unique).__name__}")


def _validate_defer(defer: DeferMode) -> DeferMode:
    if not isinstance(defer, DeferMode):
        raise TypeError(f"defer must be a DeferMode enum member, got {type(defer).__name__}")
    return defer


def _validate_on_delete(on_delete: OnDelete) -> OnDelete:
    if not isinstance(on_delete, OnDelete):
        raise TypeError(
            f"on_delete must be an OnDelete enum member, got {type(on_delete).__name__}"
        )
    return on_delete


def _validate_fk_options(options: FkOptions | None) -> FkOptions:
    if options is None:
        return FkOptions()
    if not isinstance(options, FkOptions):
        raise TypeError(f"options must be a pg.FkOptions instance, got {type(options).__name__}")
    return options


def _validate_fk_target(target: object, *, allow_type_table: bool = True) -> object:
    if isinstance(target, str):
        raise SchemaLintError(
            "string foreign-key targets are forbidden; pass a Table/Col directly, "
            "or use pg.self_fk(...) for self-references or a bridge table for cycles."
        )
    if isinstance(target, ColBase):
        return target
    if isinstance(target, type) and (meta := try_table_meta(target)) is not None:
        if meta.is_type_table:
            if not allow_type_table:
                raise SchemaLintError("Target cannot be a TypeTable here.")
            return target
        if not meta.abstract:
            if len(meta.pk_order) != 1:
                raise SchemaLintError(
                    f"Table {target.__name__} does not have a single-column primary key "
                    "(pass an explicit column or use pg.ForeignKey)."
                )
            return target
    raise TypeError(f"Foreign key target must be a Table or Col, got {target!r}")


_FORBIDDEN_DEFAULT_NODE_REASONS: dict[type[ExprNode], str] = {
    ColNode: "cannot reference columns",
    ExcludedNode: "cannot reference EXCLUDED columns",
    OldNewNode: "cannot reference OLD/NEW columns",
    SubqueryNode: "cannot contain a subquery",
    ExistsNode: "cannot contain a subquery",
    InSubqueryNode: "cannot contain a subquery",
    WindowNode: "cannot contain a window function",
    ParamNode: "cannot contain query parameters",
    FilterNode: "cannot contain aggregate FILTER clauses",
}

_AGGREGATE_FUNC_NAMES: frozenset[str] = frozenset(
    {
        "array_agg",
        "avg",
        "bit_and",
        "bit_or",
        "bit_xor",
        "bool_and",
        "bool_or",
        "count",
        "every",
        "json_agg",
        "json_object_agg",
        "jsonb_agg",
        "jsonb_object_agg",
        "max",
        "min",
        "range_agg",
        "range_intersect_agg",
        "string_agg",
        "sum",
        "xmlagg",
    }
)


def _validate_default_expr_node(root: ExprNode) -> None:
    stack: list[ExprNode] = [root]
    while stack:
        cur = stack.pop()
        reason = _FORBIDDEN_DEFAULT_NODE_REASONS.get(type(cur))
        if reason is not None:
            raise SchemaLintError(f"Column default expression {reason}.")
        if isinstance(cur, FuncNode):
            if cur.is_window:
                raise SchemaLintError(
                    f"Column default expression cannot use window function '{cur.name}'."
                )
            if (
                cur.is_aggregate
                or cur.distinct
                or cur.order_by
                or cur.within_group
                or cur.star
                or cur.name.lower() in _AGGREGATE_FUNC_NAMES
            ):
                raise SchemaLintError(
                    f"Column default expression cannot use aggregate function '{cur.name}'."
                )
        stack.extend(cur.children())


def coerce_expr_default(default: object) -> object:
    """Convert a SQL `ExprBase` default into `ServerDefault`, rejecting invalid DDL expressions."""
    if isinstance(default, ParamRefBase):
        raise SchemaLintError("Column default expression cannot contain query parameters.")
    if isinstance(default, _DefaultExpr):
        return ServerDefault(sql=default.sql, client_factory=default.client_factory)
    if not isinstance(default, ExprBase):
        return default
    node = default._as_expr_node()
    _validate_default_expr_node(node)
    return ServerDefault(sql=to_ddl_sql(node))


def pk(*, comment: str | None = None) -> _FieldReturn:
    validate_comment(comment)
    return _FieldSpec(
        primary_key=True,
        identity=True,
        server_managed=True,
        immutable=True,
        comment=comment,
    )


def col(
    *,
    default: object = UNSET,
    default_factory: Callable[[], object] | None = None,
    unique: bool | UniqueNulls = False,
    index: bool = False,
    server_managed: bool = False,
    immutable: bool = False,
    secret: bool = False,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    is_unique, nulls = _parse_unique_arg(unique)
    if secret and default is not UNSET:
        raise SchemaLintError("Columns with secret=True cannot declare a default value.")
    default = coerce_expr_default(default)
    return _FieldSpec(
        default=default,
        default_factory=default_factory,
        unique=is_unique,
        nulls=nulls,
        index=index,
        server_managed=server_managed,
        immutable=immutable,
        secret=secret,
        comment=comment,
    )


def fk(
    target: object,
    *,
    on_delete: OnDelete,
    defer: DeferMode = DeferMode.NOT_DEFERRABLE,
    unique: bool | UniqueNulls = False,
    options: FkOptions | None = None,
    default: object = UNSET,
    immutable: bool = False,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    validated_target = _validate_fk_target(target)
    on_del = _validate_on_delete(on_delete)
    defer_mode = _validate_defer(defer)
    is_unique, nulls = _parse_unique_arg(unique)
    opts = _validate_fk_options(options)
    return _FieldSpec(
        default=coerce_expr_default(default),
        unique=is_unique,
        nulls=nulls,
        immutable=immutable,
        comment=comment,
        fk_target=validated_target,
        fk_on_delete=on_del,
        fk_defer=defer_mode,
        fk_auto_index=opts.auto_index,
        fk_enforced=opts.enforced,
    )


def self_fk(
    *,
    on_delete: OnDelete,
    target_col: str | None = None,
    defer: DeferMode = DeferMode.NOT_DEFERRABLE,
    unique: bool | UniqueNulls = False,
    options: FkOptions | None = None,
    default: object = UNSET,
    immutable: bool = False,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    on_del = _validate_on_delete(on_delete)
    defer_mode = _validate_defer(defer)
    is_unique, nulls = _parse_unique_arg(unique)
    opts = _validate_fk_options(options)
    return _FieldSpec(
        default=coerce_expr_default(default),
        unique=is_unique,
        nulls=nulls,
        immutable=immutable,
        comment=comment,
        is_self_fk=True,
        self_fk_target_col=target_col,
        fk_on_delete=on_del,
        fk_defer=defer_mode,
        fk_auto_index=opts.auto_index,
        fk_enforced=opts.enforced,
    )


def logical_fk(
    target: object,
    *,
    auto_index: bool = True,
    unique: bool | UniqueNulls = False,
    default: object = UNSET,
    immutable: bool = False,
    reason: str | None = None,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    is_unique, nulls = _parse_unique_arg(unique)
    if not isinstance(auto_index, bool):
        raise TypeError(f"logical_fk(auto_index=...) must be a bool, got {auto_index!r}")
    if reason is not None and (not isinstance(reason, str) or not reason.strip()):
        raise SchemaLintError("pg.logical_fk(reason=...) must be a non-empty string.")
    validated_target = _validate_fk_target(target, allow_type_table=False)
    owner = validated_target.owner if isinstance(validated_target, ColBase) else validated_target
    owner_meta = try_table_meta(owner)
    if owner_meta is None or (not owner_meta.read_only and reason is None):
        raise SchemaLintError(
            "pg.logical_fk(...) is only for `read_only=True` external tables; "
            "use pg.fk(...) for managed tables (or pass an explicit `reason=...` "
            "for append-only audit/history references)."
        )
    return _FieldSpec(
        default=coerce_expr_default(default),
        unique=is_unique,
        nulls=nulls,
        immutable=immutable,
        comment=comment,
        fk_target=validated_target,
        fk_on_delete=OnDelete.NO_ACTION,
        fk_auto_index=auto_index,
        is_logical_fk=True,
    )


@overload
def public_id(
    version: Literal[4, 7] = 7,
    *,
    server_managed: Literal[True] = True,
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldReturn: ...
@overload
def public_id(
    version: Literal[4, 7] = 7,
    *,
    server_managed: Literal[False],
    default: UnsetType,
    comment: str | None = None,
) -> _FieldReturn: ...
@overload
def public_id(
    version: Literal[4, 7] = 7,
    *,
    server_managed: Literal[False],
    comment: str | None = None,
) -> _FieldReturn: ...
def public_id(
    version: int = 7,
    *,
    server_managed: bool = True,
    default: object = UNSET,
    init: bool = False,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    if isinstance(version, bool) or version not in (4, 7):
        raise SchemaLintError(f"pg.public_id(version=...) must be 4 or 7, got {version!r}")
    if not isinstance(server_managed, bool):
        raise TypeError(f"pg.public_id(server_managed=...) must be a bool, got {server_managed!r}")
    if init is not False:
        raise SchemaLintError("pg.public_id(init=...) must be False.")
    if default is not UNSET:
        raise SchemaLintError(
            "pg.public_id() cannot take a custom default; use pg.UNSET to allow server fallback."
        )
    sql = "uuidv7()" if version == 7 else "gen_random_uuid()"
    return _FieldSpec(
        unique=True,
        default_sql=sql,
        server_managed=server_managed,
        immutable=True,
        is_public_id=True,
        comment=comment,
    )


def created_at(*, init: Literal[False] = False, comment: str | None = None) -> _FieldReturn:
    validate_comment(comment)
    if init is not False:
        raise SchemaLintError("pg.created_at(init=...) must be False.")
    return _FieldSpec(
        default_sql="now()",
        server_managed=True,
        immutable=True,
        is_created_at=True,
        comment=comment,
    )


def updated_at(
    *,
    ignore: Sequence[str] = (),
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    if init is not False:
        raise SchemaLintError("pg.updated_at(init=...) must be False.")
    if isinstance(ignore, (str, bytes)):
        raise SchemaLintError(
            "pg.updated_at(ignore=...) expects a sequence of column names, not a bare str."
        )
    ignore_tuple = tuple(dict.fromkeys(ignore))
    if any(not isinstance(c, str) or not c.strip() for c in ignore_tuple):
        raise SchemaLintError("pg.updated_at(ignore=...) requires non-empty column names.")
    return _FieldSpec(
        default_sql="now()",
        server_managed=True,
        is_updated_at=True,
        updated_at_ignore=ignore_tuple,
        comment=comment,
    )


def generated(
    expr: Callable[[_FieldReturn], ExprBase] | None = None,
    *,
    mode: GeneratedMode = GeneratedMode.VIRTUAL,
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    if expr is not None and not callable(expr):
        raise TypeError(
            f"pg.generated(expr, ...) expects a callable (e.g. lambda t: ...), "
            f"got {type(expr).__name__}"
        )
    if not isinstance(mode, GeneratedMode):
        raise TypeError(f"pg.generated(mode=...) must be GeneratedMode, got {type(mode).__name__}")
    if init is not False:
        raise SchemaLintError("pg.generated(init=...) must be False.")
    return _FieldSpec(
        server_managed=True,
        immutable=True,
        generated_mode=mode,
        generated_expr=expr,
        comment=comment,
    )


def discriminator(
    target: object,
    *,
    on_delete: OnDelete = OnDelete.RESTRICT,
    auto_index: bool = True,
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    on_del = _validate_on_delete(on_delete)
    if not isinstance(auto_index, bool):
        raise TypeError(f"discriminator(auto_index=...) must be a bool, got {auto_index!r}")
    if init is not False:
        raise SchemaLintError("pg.discriminator(init=...) must be False.")
    if isinstance(target, str):
        raise SchemaLintError("string discriminators are forbidden; pass a pg.TypeTable subclass.")
    if isinstance(target, ColBase):
        owner_meta = try_table_meta(target.owner)
        if owner_meta is None or not owner_meta.is_type_table:
            raise SchemaLintError("pg.discriminator(...) column must belong to a pg.TypeTable.")
        if not target.primary_key:
            raise SchemaLintError(
                "pg.discriminator(...) must reference the TypeTable primary key column."
            )
        target = target.owner
    elif not (
        isinstance(target, type)
        and (t_meta := try_table_meta(target)) is not None
        and t_meta.is_type_table
    ):
        raise SchemaLintError("pg.discriminator(...) target must belong to a pg.TypeTable.")
    return _FieldSpec(
        discriminator_target=target,
        fk_on_delete=on_del,
        fk_auto_index=auto_index,
        comment=comment,
    )


def _resolve_partition_strategy(
    fk: object, strategy: PartitionStrategy | None
) -> tuple[object, PartitionStrategy | None]:
    if isinstance(fk, PartitionStrategy):
        if strategy is not None:
            raise SchemaLintError(
                "pg.partition_key() cannot receive PartitionStrategy both positionally "
                "and via strategy=."
            )
        return None, fk
    if strategy is not None and not isinstance(strategy, PartitionStrategy):
        raise TypeError(
            f"pg.partition_key(strategy=...) must be PartitionStrategy, "
            f"got {type(strategy).__name__}"
        )
    return fk, strategy


type _PartitionDefault = (
    ServerDefault
    | ExprBase
    | UnsetType
    | int
    | str
    | bool
    | date
    | datetime
    | Decimal
    | UUID
    | None
)


@overload
def partition_key(
    fk: PartitionStrategy | None = None,
    *,
    strategy: PartitionStrategy | None = None,
    default: _PartitionDefault = UNSET,
    comment: str | None = None,
) -> _FieldReturn: ...


@overload
def partition_key(
    fk: object,
    *,
    on_delete: OnDelete,
    strategy: PartitionStrategy | None = None,
    defer: DeferMode = DeferMode.NOT_DEFERRABLE,
    options: FkOptions | None = None,
    default: _PartitionDefault = UNSET,
    comment: str | None = None,
) -> _FieldReturn: ...


def partition_key(
    fk: object = None,
    *,
    on_delete: OnDelete | None = None,
    strategy: PartitionStrategy | None = None,
    defer: DeferMode = DeferMode.NOT_DEFERRABLE,
    options: FkOptions | None = None,
    default: _PartitionDefault = UNSET,
    comment: str | None = None,
) -> _FieldReturn:
    validate_comment(comment)
    coerced_default = coerce_expr_default(default)
    fk_arg, eff_strategy = _resolve_partition_strategy(fk, strategy)
    if fk_arg is None:
        if on_delete is not None:
            raise SchemaLintError(
                "pg.partition_key(on_delete=...) is only valid when `fk` is given."
            )
        return _FieldSpec(
            primary_key=True,
            identity=False,
            is_partition_key=True,
            partition_strategy=eff_strategy,
            default=coerced_default,
            comment=comment,
        )
    validated_target = _validate_fk_target(fk_arg)
    if on_delete is None:
        raise SchemaLintError("pg.partition_key(fk) requires an explicit `on_delete=...`.")
    on_del = _validate_on_delete(on_delete)
    defer_mode = _validate_defer(defer)
    opts = _validate_fk_options(options)
    return _FieldSpec(
        primary_key=True,
        identity=False,
        is_partition_key=True,
        partition_strategy=eff_strategy,
        default=coerced_default,
        fk_target=validated_target,
        fk_on_delete=on_del,
        fk_defer=defer_mode,
        fk_auto_index=opts.auto_index,
        fk_enforced=opts.enforced,
        comment=comment,
    )


def _system_col[T](table: object, col_name: str, *, pg_type: str, py_type: object) -> Col[T]:
    meta = try_table_meta(table)
    alias = meta.alias if meta is not None else None
    owner = meta.table_cls if (meta is not None and meta.table_cls is not None) else table
    owner_cls: type[object] = owner if isinstance(owner, type) else type(owner)
    return Col(
        name=col_name,
        resolved=ResolvedType(pg_type=pg_type, py_type=py_type, nullable=False),
        owner=owner_cls,
        spec=_FieldSpec(server_managed=True),
        table_alias=alias,
        is_system=True,
    )


def xmin[T](table: T) -> Col[int]:
    """PostgreSQL `xmin` system column descriptor for optimistic concurrency checks."""
    return _system_col(table, "xmin", pg_type="xid", py_type=int)


def xmax[T](table: T) -> Col[int]:
    """PostgreSQL `xmax` system column descriptor (`xmax = 0` detects freshly inserted rows)."""
    return _system_col(table, "xmax", pg_type="xid", py_type=int)


def ctid[T](table: T) -> Col[Tid]:
    """PostgreSQL `ctid` physical row-location system column (`tid`) for bounded batch DML."""
    return _system_col(table, "ctid", pg_type="tid", py_type=Tid)

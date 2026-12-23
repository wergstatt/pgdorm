from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any, Literal, overload

from pgdorm.enums import (
    DeferMode,
    GeneratedMode,
    OnDelete,
    UniqueNulls,
    _require_enum,
)
from pgdorm.model._expr import (
    DEFAULT_FK_OPTIONS,
    UNSET,
    DiscriminatorSpec,
    FkOptions,
    ForeignKeySpec,
    GeneratedSpec,
    LogicalForeignKeySpec,
    PgValue,
    SchemaLintError,
    SelfForeignKeySpec,
    ServerDefault,
    ServerDefaultExprBase,
    TableRef,
    UnsetType,
    _FieldSpec,
    is_plain_int,
    normalize_unique_arg,
)
from pgdorm.model._fields._columns import ColBase

type _FieldSpecReturn = Any  # typing-boundary: PEP 681 dataclass_transform field_specifier


def _require_init_false(init: object, fn_name: str) -> None:
    if init is not False:
        raise SchemaLintError(f"{fn_name}(init=...) must be False, got {init!r}")


def generated(
    *,
    mode: GeneratedMode = GeneratedMode.VIRTUAL,
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldSpecReturn:
    _require_init_false(init, "pg.generated")
    _require_enum(mode, GeneratedMode, param="mode")
    return _FieldSpec(
        default=None,
        generated=GeneratedSpec(expr_sql="", stored=(mode is GeneratedMode.STORED)),
        comment=comment,
    )


def created_at(*, init: Literal[False] = False, comment: str | None = None) -> _FieldSpecReturn:
    """Opt-in `timestamptz NOT NULL DEFAULT now()`, set by the server once and never written."""
    _require_init_false(init, "pg.created_at")
    return _FieldSpec(server_managed=True, default_sql="now()", stamp="created", comment=comment)


def _normalize_stamp_ignore(ignore: Sequence[str]) -> tuple[str, ...]:
    if isinstance(ignore, str):
        raise SchemaLintError(
            "pg.updated_at(ignore=...) expects a sequence of column names, not a bare str "
            f"(use ignore=({ignore!r},))"
        )
    out: list[str] = []
    for item in ignore:
        if not isinstance(item, str) or not item.strip():
            raise SchemaLintError(
                f"pg.updated_at(ignore=...) entries must be non-empty column names, got {item!r}"
            )
        if item not in out:
            out.append(item)
    return tuple(out)


def updated_at(
    *,
    init: Literal[False] = False,
    comment: str | None = None,
    ignore: Sequence[str] = (),
) -> _FieldSpecReturn:
    """Opt-in `timestamptz NOT NULL DEFAULT now()` re-stamped with `now()` on UPDATE/upsert/MERGE.

    When `ignore` names noisy columns (e.g. `ignore=("view_count",)`), updates targeting *only*
    ignored columns skip auto-stamping `updated_at`.
    """
    _require_init_false(init, "pg.updated_at")
    return _FieldSpec(
        server_managed=True,
        default_sql="now()",
        stamp="updated",
        stamp_ignore=_normalize_stamp_ignore(ignore),
        comment=comment,
    )


def _with_default(
    spec: _FieldSpec,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType,
    default_factory: Callable[[], PgValue] | None = None,
) -> _FieldSpec:
    if isinstance(default, (ServerDefault, ServerDefaultExprBase)):
        if default.client_factory is not None and default_factory is not None:
            raise SchemaLintError(
                "Cannot combine ServerDefault(client_factory=...) with default_factory=...."
            )
        return replace(
            spec,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory or default_factory,
        )
    return replace(spec, default=default, default_factory=default_factory)


def col(
    *,
    unique: bool | UniqueNulls = False,
    index: bool = False,
    server_managed: bool = False,
    immutable: bool = False,
    secret: bool = False,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
    default_factory: Callable[[], PgValue] | None = None,
    comment: str | None = None,
) -> _FieldSpecReturn:
    is_unique, nulls = normalize_unique_arg(unique, context="pg.col(unique=...)")
    return _with_default(
        _FieldSpec(
            unique=is_unique,
            nulls=nulls,
            index=index,
            server_managed=server_managed,
            immutable=immutable,
            secret=secret,
            comment=comment,
        ),
        default,
        default_factory,
    )


def jsonb(
    *,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
    default_factory: Callable[[], PgValue] | None = None,
    index: bool = False,
    immutable: bool = False,
    comment: str | None = None,
) -> _FieldSpecReturn:
    """Declare a typed PostgreSQL `JSONB` column."""
    return _with_default(
        _FieldSpec(
            is_jsonb=True,
            index=index,
            immutable=immutable,
            comment=comment,
        ),
        default,
        default_factory,
    )


def pk(*, comment: str | None = None) -> _FieldSpecReturn:
    """Declare `<table_name>_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY`."""
    return _FieldSpec(primary_key=True, comment=comment)


@overload
def public_id(
    version: Literal[4, 7] = 7,
    *,
    server_managed: Literal[True] = True,
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldSpecReturn: ...


@overload
def public_id(
    version: Literal[4, 7] = 7,
    *,
    server_managed: Literal[False],
    default: UnsetType = UNSET,
    comment: str | None = None,
) -> _FieldSpecReturn: ...


def public_id(
    version: Literal[4, 7] = 7,
    *,
    server_managed: bool = True,
    init: Literal[False] = False,
    default: UnsetType = UNSET,
    comment: str | None = None,
) -> _FieldSpecReturn:
    """Write-once `UUID NOT NULL UNIQUE DEFAULT uuidv7()` (or `gen_random_uuid()`).

    With `server_managed=True` (default), the column is excluded from `Table(...)` and `Create[T]`.
    With `server_managed=False`, pass `default=pg.UNSET` so PEP 681 type checkers (`ty`, `pyright`)
    treat the UUID as optional in `Table(...)` (omitting `default=` makes it caller-required).
    """
    _require_init_false(init, "pg.public_id")
    if default is not UNSET:
        raise SchemaLintError(
            "pg.public_id(default=...) cannot take a custom default; "
            "omit `default` or pass `pg.UNSET` to use the server-side UUID default."
        )
    if not is_plain_int(version) or version not in (4, 7):
        raise SchemaLintError(f"pg.public_id(version=...) must be 4 or 7, got {version!r}")
    if not isinstance(server_managed, bool):
        raise TypeError(
            f"pg.public_id(server_managed=...) must be a bool, got {type(server_managed).__name__}"
        )
    default_sql = "uuidv7()" if version == 7 else "gen_random_uuid()"
    return _FieldSpec(
        unique=True,
        server_managed=server_managed,
        immutable=True,
        default_sql=default_sql,
        is_public_id=True,
        comment=comment,
    )


def _require_fk_options(options: FkOptions) -> FkOptions:
    if not isinstance(options, FkOptions):
        raise TypeError(f"options must be a pg.FkOptions instance, got {type(options).__name__}")
    return options


def _build_fk_spec(
    target: ColBase | TableRef,
    *,
    on_delete: OnDelete,
    defer: DeferMode = DeferMode.NOT_DEFERRABLE,
    options: FkOptions = DEFAULT_FK_OPTIONS,
) -> ForeignKeySpec:
    opts = _require_fk_options(options)
    ref_schema, ref_table, ref_col, ref_tt, ref_ro, ref_pg_type = _resolve_fk_target(target)
    return ForeignKeySpec(
        ref_table=ref_table,
        ref_column=ref_col,
        ref_schema=ref_schema,
        on_delete=on_delete,
        auto_index=opts.auto_index,
        defer=defer,
        enforced=opts.enforced,
        ref_type_table=ref_tt,
        ref_read_only=ref_ro,
        ref_pg_type=ref_pg_type,
    )


def partition_key(
    fk: ColBase | TableRef | None = None,
    *,
    on_delete: OnDelete | None = None,
    auto_index: bool = True,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
    comment: str | None = None,
) -> _FieldSpecReturn:
    """Declare a required partition-key column (part of a partitioned table's composite PK)."""
    fk_spec: ForeignKeySpec | None = None
    if fk is not None:
        if on_delete is None:
            raise SchemaLintError(
                "pg.partition_key(fk, ...) requires an explicit `on_delete=pg.enums.OnDelete.*`."
            )
        _require_enum(on_delete, OnDelete, param="on_delete")
        fk_spec = _build_fk_spec(fk, on_delete=on_delete, options=FkOptions(auto_index=auto_index))
    elif on_delete is not None:
        raise SchemaLintError("pg.partition_key(on_delete=...) is only valid when `fk` is given.")
    return _with_default(
        _FieldSpec(primary_key=True, partition_key=True, fk=fk_spec, comment=comment), default
    )


def _resolve_fk_target(
    target: ColBase | TableRef,
) -> tuple[str | None, str, str, TableRef | None, bool, str]:
    if isinstance(target, str):
        raise SchemaLintError(
            f"pg.fk({target!r}): string foreign-key targets are forbidden; pass a Table class "
            "or Col descriptor directly (use pg.self_fk(...) for self-references, or a bridge "
            "table for mutual cross-schema links)."
        )
    if isinstance(target, ColBase):
        owner, col_name, ref_pg_type = target.owner, target.name, target.pg_type
    else:
        pk_order: tuple[str, ...] = getattr(target, "__pg_pk_order__", ())
        if len(pk_order) != 1:
            raise SchemaLintError(
                f"pg.fk({target.__name__}) requires a single-column primary key; "
                "pass an explicit column or use pg.ForeignKey(...)."
            )
        owner, col_name = target, pk_order[0]
        pk_cols: Mapping[str, ColBase] = getattr(owner, "__pg_columns__", {})
        ref_pg_type = pk_cols[col_name].pg_type
    ref_tt = owner if getattr(owner, "__pg_is_type_table__", False) else None
    ref_ro = bool(getattr(owner, "__pg_read_only__", False))
    return owner.__pg_schema__, owner.__pg_table__, col_name, ref_tt, ref_ro, ref_pg_type


def fk(
    target: ColBase | TableRef,
    *,
    on_delete: OnDelete,
    unique: bool | UniqueNulls = False,
    defer: DeferMode = DeferMode.NOT_DEFERRABLE,
    immutable: bool = False,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
    comment: str | None = None,
    options: FkOptions = DEFAULT_FK_OPTIONS,
) -> _FieldSpecReturn:
    _require_enum(on_delete, OnDelete, param="on_delete")
    is_unique, nulls = normalize_unique_arg(unique, context="pg.fk(unique=...)")
    fk_spec = _build_fk_spec(target, on_delete=on_delete, defer=defer, options=options)
    return _with_default(
        _FieldSpec(unique=is_unique, nulls=nulls, immutable=immutable, fk=fk_spec, comment=comment),
        default,
    )


def logical_fk(
    target: ColBase | TableRef,
    *,
    auto_index: bool = True,
    unique: bool | UniqueNulls = False,
    immutable: bool = False,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
    comment: str | None = None,
) -> _FieldSpecReturn:
    """Declare a logical (non-DDL) foreign key to an external `read_only=True` table."""
    is_unique, nulls = normalize_unique_arg(unique, context="pg.logical_fk(unique=...)")
    ref_schema, ref_table, ref_col, _ref_tt, ref_ro, ref_pg_type = _resolve_fk_target(target)
    if not ref_ro:
        raise SchemaLintError(
            "`pg.logical_fk(...)` is only for `read_only=True` external tables; "
            "use `pg.fk(..., on_delete=...)` for managed tables."
        )
    lfk_spec = LogicalForeignKeySpec(
        ref_schema=ref_schema,
        ref_table=ref_table,
        ref_column=ref_col,
        auto_index=auto_index,
        ref_pg_type=ref_pg_type,
        ref_read_only=ref_ro,
    )
    return _with_default(
        _FieldSpec(
            unique=is_unique, nulls=nulls, immutable=immutable, logical_fk=lfk_spec, comment=comment
        ),
        default,
    )


def self_fk(
    *,
    on_delete: OnDelete,
    target_col: str | None = None,
    unique: bool | UniqueNulls = False,
    defer: DeferMode = DeferMode.NOT_DEFERRABLE,
    immutable: bool = False,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
    comment: str | None = None,
    options: FkOptions = DEFAULT_FK_OPTIONS,
) -> _FieldSpecReturn:
    _require_enum(on_delete, OnDelete, param="on_delete")
    is_unique, nulls = normalize_unique_arg(unique, context="pg.self_fk(unique=...)")
    opts = _require_fk_options(options)
    sfk = SelfForeignKeySpec(
        ref_column=target_col,
        on_delete=on_delete,
        auto_index=opts.auto_index,
        defer=defer,
        enforced=opts.enforced,
    )
    return _with_default(
        _FieldSpec(
            unique=is_unique, nulls=nulls, immutable=immutable, self_fk=sfk, comment=comment
        ),
        default,
    )


def discriminator(
    target: ColBase | TableRef,
    *,
    on_delete: OnDelete = OnDelete.RESTRICT,
    auto_index: bool = True,
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldSpecReturn:
    _require_init_false(init, "pg.discriminator")
    if isinstance(target, ColBase):
        owner = target.owner
        col_desc = target
    elif isinstance(target, type) and getattr(target, "__pg_is_type_table__", False):
        owner = target
        pk_cols: dict[str, ColBase] = getattr(target, "__pg_columns__", {})
        col_desc = pk_cols[f"{target.__pg_table__}_id"]
    else:
        raise SchemaLintError("TypeTable PK required; string discriminators are forbidden.")
    enum_cls = getattr(owner, "__pg_type_enum__", None)
    if not getattr(owner, "__pg_is_type_table__", False) or enum_cls is None:
        raise SchemaLintError(f"{owner.__name__}.{col_desc.name} must belong to a pg.TypeTable.")
    if not col_desc.primary_key:
        raise SchemaLintError(f"{owner.__name__}.{col_desc.name} must be a primary key column.")
    return _FieldSpec(
        default=None,
        fk=ForeignKeySpec(
            ref_table=owner.__pg_table__,
            ref_column=col_desc.name,
            ref_schema=owner.__pg_schema__,
            on_delete=on_delete,
            auto_index=auto_index,
        ),
        discriminator=DiscriminatorSpec(
            type_table=owner,
            ref_column=col_desc.name,
            enum_type=enum_cls,
            pg_type=col_desc.pg_type,
        ),
        comment=comment,
    )


# PEP 681 field specifiers for `pg.Table` (`dataclass_transform`), in one place.
# `pk` is intentionally omitted so bare `= pg.pk()` stays optional in `__init__` (identity default).
FIELD_SPECIFIERS = (
    col,
    jsonb,
    fk,
    logical_fk,
    self_fk,
    generated,
    discriminator,
    created_at,
    updated_at,
    public_id,
    partition_key,
)

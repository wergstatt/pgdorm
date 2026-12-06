from collections.abc import Callable
from typing import Any, Literal

from pgdorm.enums import GeneratedMode, OnDelete, UniqueNulls, _require_enum, _require_opt_enum
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import DiscriminatorSpec
from pgdorm.model._defaults import (
    ForeignKeySpec,
    GeneratedSpec,
    SelfForeignKeySpec,
    ServerDefault,
    ServerDefaultExprBase,
    _FieldSpec,
)
from pgdorm.model._types import (
    UNSET,
    PgValue,
    SchemaLintError,
    TableRef,
    UnsetType,
)


def generated(
    *,
    mode: GeneratedMode = GeneratedMode.VIRTUAL,
    init: Literal[False] = False,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    _ = init
    _require_enum(mode, GeneratedMode, param="mode")
    return _FieldSpec(
        default=None,
        generated=GeneratedSpec(expr_sql="", stored=(mode is GeneratedMode.STORED)),
    )


def created_at(
    *, init: Literal[False] = False
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    """Opt-in `timestamptz NOT NULL DEFAULT now()`, set by the server once and never written."""
    _ = init
    return _FieldSpec(server_managed=True, default_sql="now()", stamp="created")


def updated_at(
    *, init: Literal[False] = False
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    """Opt-in `timestamptz NOT NULL DEFAULT now()` that every pgdorm UPDATE, upsert, and MERGE
    update arm re-stamps with `now()` (transaction time). Writers outside pgdorm do not touch it."""
    _ = init
    return _FieldSpec(server_managed=True, default_sql="now()", stamp="updated")


def _validate_col_modifiers(
    *,
    max_len: int | None,
    precision: int | None,
    scale: int | None,
) -> None:
    if max_len is not None and max_len <= 0:
        raise SchemaLintError(f"pg.col(max_len=...) must be positive, got {max_len!r}")
    if precision is not None and precision <= 0:
        raise SchemaLintError(f"pg.col(precision=...) must be positive, got {precision!r}")
    if scale is not None and precision is None:
        raise SchemaLintError("pg.col(scale=...) requires precision=...")
    if max_len is not None and precision is not None:
        raise SchemaLintError("pg.col(...) cannot combine max_len= with precision=")


def col(  # noqa: PLR0913
    *,
    unique: bool = False,
    nulls: UniqueNulls | None = None,
    index: bool = False,
    max_len: int | None = None,
    precision: int | None = None,
    scale: int | None = None,
    server_managed: bool = False,
    secret: bool = False,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
    default_factory: Callable[[], PgValue] | None = None,
    comment: str | None = None,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    _require_opt_enum(nulls, UniqueNulls, param="nulls")
    _validate_col_modifiers(max_len=max_len, precision=precision, scale=scale)
    if isinstance(default, (ServerDefault, ServerDefaultExprBase)):
        return _FieldSpec(
            unique=unique,
            nulls=nulls,
            index=index,
            max_length=max_len,
            numeric_precision=precision,
            numeric_scale=scale,
            server_managed=server_managed,
            secret=secret,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory,
            comment=comment,
        )
    return _FieldSpec(
        unique=unique,
        nulls=nulls,
        index=index,
        max_length=max_len,
        numeric_precision=precision,
        numeric_scale=scale,
        server_managed=server_managed,
        secret=secret,
        default=default,
        default_factory=default_factory,
        comment=comment,
    )


def pk(
    *,
    default: ServerDefault | UnsetType = UNSET,
    server_managed: bool = False,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    if isinstance(default, ServerDefault):
        if not default.is_pk_mode:
            raise SchemaLintError(
                "pg.pk(default=...) only accepts pg.identity(), pg.uuidv4(), pg.uuidv7(), "
                "or no default."
            )
        return _FieldSpec(
            primary_key=True,
            identity=default.is_identity,
            server_managed=server_managed,
            default_sql=default.sql,
            default_factory=default.client_factory,
        )
    if default is not UNSET:
        raise SchemaLintError(
            "pg.pk(default=...) only accepts pg.identity(), pg.uuidv4(), pg.uuidv7(), "
            "or no default."
        )
    return _FieldSpec(primary_key=True, server_managed=server_managed)


def _resolve_fk_target(target: ColBase | TableRef) -> tuple[str | None, str, str, TableRef | None]:
    if isinstance(target, ColBase):
        owner = target.owner
        ref_tt = owner if getattr(owner, "__pg_is_type_table__", False) else None
        return owner.__pg_schema__, owner.__pg_table__, target.name, ref_tt
    pk_order: tuple[str, ...] = getattr(target, "__pg_pk_order__", ())
    if len(pk_order) != 1:
        raise SchemaLintError(
            f"pg.fk({target.__name__}) requires a single-column primary key; "
            "pass an explicit column or use pg.ForeignKey(...)."
        )
    ref_tt = target if getattr(target, "__pg_is_type_table__", False) else None
    return target.__pg_schema__, target.__pg_table__, pk_order[0], ref_tt


def fk(  # noqa: PLR0913
    target: ColBase | TableRef,
    *,
    on_delete: OnDelete,
    auto_index: bool = True,
    unique: bool = False,
    nulls: UniqueNulls | None = None,
    deferrable: bool = False,
    initially_deferred: bool = False,
    enforced: bool = True,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    _require_enum(on_delete, OnDelete, param="on_delete")
    _require_opt_enum(nulls, UniqueNulls, param="nulls")
    ref_schema, ref_table, ref_col, ref_tt = _resolve_fk_target(target)
    fk_spec = ForeignKeySpec(
        ref_table=ref_table,
        ref_column=ref_col,
        ref_schema=ref_schema,
        on_delete=on_delete,
        auto_index=auto_index,
        deferrable=deferrable,
        initially_deferred=initially_deferred,
        enforced=enforced,
        ref_type_table=ref_tt,
    )
    if isinstance(default, (ServerDefault, ServerDefaultExprBase)):
        return _FieldSpec(
            unique=unique,
            nulls=nulls,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory,
            fk=fk_spec,
        )
    return _FieldSpec(unique=unique, nulls=nulls, default=default, fk=fk_spec)


def self_fk(  # noqa: PLR0913
    target_col: str | None = None,
    *,
    on_delete: OnDelete,
    auto_index: bool = True,
    unique: bool = False,
    nulls: UniqueNulls | None = None,
    deferrable: bool = False,
    initially_deferred: bool = False,
    enforced: bool = True,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    _require_enum(on_delete, OnDelete, param="on_delete")
    _require_opt_enum(nulls, UniqueNulls, param="nulls")
    sfk = SelfForeignKeySpec(
        ref_column=target_col,
        on_delete=on_delete,
        auto_index=auto_index,
        deferrable=deferrable,
        initially_deferred=initially_deferred,
        enforced=enforced,
    )
    if isinstance(default, (ServerDefault, ServerDefaultExprBase)):
        return _FieldSpec(
            unique=unique,
            nulls=nulls,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory,
            self_fk=sfk,
        )
    return _FieldSpec(unique=unique, nulls=nulls, default=default, self_fk=sfk)


def discriminator(
    target: ColBase | TableRef,
    *,
    on_delete: OnDelete = OnDelete.RESTRICT,
    auto_index: bool = True,
    init: Literal[False] = False,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    _ = init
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
    )


# PEP 681 field specifiers for `pg.Table` (`dataclass_transform`), in one place.
FIELD_SPECIFIERS = (col, pk, fk, self_fk, generated, discriminator, created_at, updated_at)

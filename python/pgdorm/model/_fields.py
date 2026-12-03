from collections.abc import Callable
from typing import Any, Literal

from pgdorm.enums import GeneratedMode, OnDelete, _require_enum
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import (
    DiscriminatorSpec,
    ForeignKeySpec,
    GeneratedSpec,
    SelfForeignKeySpec,
    _FieldSpec,
)
from pgdorm.model._defaults import ServerDefault, ServerDefaultExprBase
from pgdorm.model._types import (
    UNSET,
    PgValue,
    SchemaLintError,
    TableRef,
    UnsetType,
)


def generated(
    expr_sql: str,
    *,
    mode: GeneratedMode = GeneratedMode.VIRTUAL,
    init: Literal[False] = False,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    _ = init
    _require_enum(mode, GeneratedMode, param="mode")
    return _FieldSpec(
        default=None,
        generated=GeneratedSpec(expr_sql=expr_sql, stored=(mode is GeneratedMode.STORED)),
    )


def _validate_col_modifiers(
    *,
    max_len: int | None,
    precision: int | None,
    scale: int | None,
    check: str | None,
) -> str | None:
    if max_len is not None and max_len <= 0:
        raise SchemaLintError(f"pg.col(max_len=...) must be positive, got {max_len!r}")
    if precision is not None and precision <= 0:
        raise SchemaLintError(f"pg.col(precision=...) must be positive, got {precision!r}")
    if scale is not None and precision is None:
        raise SchemaLintError("pg.col(scale=...) requires precision=...")
    if max_len is not None and precision is not None:
        raise SchemaLintError("pg.col(...) cannot combine max_len= with precision=")
    if check is not None:
        stripped = check.strip()
        if not stripped:
            raise SchemaLintError("pg.col(check=...) requires a non-empty SQL predicate")
        return stripped
    return None


def col(
    *,
    unique: bool = False,
    index: bool = False,
    check: str | None = None,
    max_len: int | None = None,
    precision: int | None = None,
    scale: int | None = None,
    server_managed: bool = False,
    secret: bool = False,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
    default_factory: Callable[[], PgValue] | None = None,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    clean_check = _validate_col_modifiers(
        max_len=max_len, precision=precision, scale=scale, check=check
    )
    if isinstance(default, (ServerDefault, ServerDefaultExprBase)):
        return _FieldSpec(
            unique=unique,
            index=index,
            check_sql=clean_check,
            max_length=max_len,
            numeric_precision=precision,
            numeric_scale=scale,
            server_managed=server_managed,
            secret=secret,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory,
        )
    return _FieldSpec(
        unique=unique,
        index=index,
        check_sql=clean_check,
        max_length=max_len,
        numeric_precision=precision,
        numeric_scale=scale,
        server_managed=server_managed,
        secret=secret,
        default=default,
        default_factory=default_factory,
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


def _resolve_fk_target(target: ColBase | TableRef) -> tuple[str | None, str, str]:
    if isinstance(target, ColBase):
        return target.owner.__pg_schema__, target.owner.__pg_table__, target.name
    pk_order: tuple[str, ...] = getattr(target, "__pg_pk_order__", ())
    if len(pk_order) != 1:
        raise SchemaLintError(
            f"pg.fk({target.__name__}) requires a single-column primary key; "
            "pass an explicit column or use pg.ForeignKey(...)."
        )
    return target.__pg_schema__, target.__pg_table__, pk_order[0]


def fk(
    target: ColBase | TableRef,
    *,
    on_delete: OnDelete | None = None,
    auto_index: bool = True,
    unique: bool = False,
    deferrable: bool = False,
    initially_deferred: bool = False,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    ref_schema, ref_table, ref_col = _resolve_fk_target(target)
    fk_spec = ForeignKeySpec(
        ref_table=ref_table,
        ref_column=ref_col,
        ref_schema=ref_schema,
        on_delete=on_delete,
        auto_index=auto_index,
        deferrable=deferrable,
        initially_deferred=initially_deferred,
    )
    if isinstance(default, (ServerDefault, ServerDefaultExprBase)):
        return _FieldSpec(
            unique=unique,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory,
            fk=fk_spec,
        )
    return _FieldSpec(unique=unique, default=default, fk=fk_spec)


def self_fk(
    target_col: str | None = None,
    *,
    on_delete: OnDelete | None = None,
    auto_index: bool = True,
    unique: bool = False,
    deferrable: bool = False,
    initially_deferred: bool = False,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    sfk = SelfForeignKeySpec(
        ref_column=target_col,
        on_delete=on_delete,
        auto_index=auto_index,
        deferrable=deferrable,
        initially_deferred=initially_deferred,
    )
    if isinstance(default, (ServerDefault, ServerDefaultExprBase)):
        return _FieldSpec(
            unique=unique,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory,
            self_fk=sfk,
        )
    return _FieldSpec(unique=unique, default=default, self_fk=sfk)


def discriminator(
    target: ColBase,
    *,
    on_delete: OnDelete = OnDelete.RESTRICT,
    auto_index: bool = True,
    init: Literal[False] = False,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    _ = init
    if not isinstance(target, ColBase):
        raise SchemaLintError("TypeTable PK required; string discriminators are forbidden.")
    owner = target.owner
    enum_cls = getattr(owner, "__pg_type_enum__", None)
    if not getattr(owner, "__pg_is_type_table__", False) or enum_cls is None:
        raise SchemaLintError(f"{owner.__name__}.{target.name} must belong to a pg.TypeTable.")
    if not target.primary_key:
        raise SchemaLintError(f"{owner.__name__}.{target.name} must be a primary key column.")
    return _FieldSpec(
        default=None,
        fk=ForeignKeySpec(
            ref_table=owner.__pg_table__,
            ref_column=target.name,
            ref_schema=owner.__pg_schema__,
            on_delete=on_delete,
            auto_index=auto_index,
        ),
        discriminator=DiscriminatorSpec(
            type_table=owner,
            ref_column=target.name,
            enum_type=enum_cls,
            pg_type=target.pg_type,
        ),
    )

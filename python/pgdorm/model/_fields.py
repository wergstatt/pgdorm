from collections.abc import Callable
from typing import Any, Literal

from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import DiscriminatorSpec, ForeignKeySpec, GeneratedSpec, _FieldSpec
from pgdorm.model._defaults import ServerDefault, ServerDefaultExprBase
from pgdorm.model._types import (
    UNSET,
    PgValue,
    ReferentialAction,
    SchemaLintError,
    UnsetType,
)


def generated(
    expr_sql: str,
    *,
    mode: Literal["virtual", "stored"] = "virtual",
    init: Literal[False] = False,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    _ = init
    return _FieldSpec(
        default=None,
        generated=GeneratedSpec(expr_sql=expr_sql, stored=(mode == "stored")),
    )


def col(
    *,
    unique: bool = False,
    server_managed: bool = False,
    secret: bool = False,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
    default_factory: Callable[[], PgValue] | None = None,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    if isinstance(default, (ServerDefault, ServerDefaultExprBase)):
        return _FieldSpec(
            unique=unique,
            server_managed=server_managed,
            secret=secret,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory,
        )
    return _FieldSpec(
        unique=unique,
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


def fk(
    target: ColBase,
    *,
    on_delete: ReferentialAction | None = None,
    auto_index: bool = True,
    deferrable: bool = False,
    initially_deferred: bool = False,
    default: PgValue | UnsetType = UNSET,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    return _FieldSpec(
        default=default,
        fk=ForeignKeySpec(
            ref_table=target.owner.__pg_table__,
            ref_column=target.name,
            ref_schema=target.owner.__pg_schema__,
            on_delete=on_delete,
            auto_index=auto_index,
            deferrable=deferrable,
            initially_deferred=initially_deferred,
        ),
    )


def discriminator(
    target: ColBase,
    *,
    on_delete: ReferentialAction = "restrict",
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

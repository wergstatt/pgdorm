"""Column type modifiers (`CustomType`, `TypeDecorator`, `MaxLen`, `Numeric`, `Range`)."""

from dataclasses import dataclass, field, replace

from pgdorm.model._expr._types_custom import (
    Extension,
    PgValue,
    ResolvedColType,
    SchemaLintError,
    _reject_json_pg_type,
    _require_opt_extension,
    is_plain_int,
    validate_pg_type_name,
    validate_qual_ident,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class CustomType:
    """Bind a custom/extension PostgreSQL type (PG enum, domain, citext, vector, geometry)."""

    pg_type: str = field(kw_only=False)
    extension: Extension | None = None

    def __post_init__(self) -> None:
        _reject_json_pg_type(self.pg_type)
        _require_opt_extension(self.extension, owner="CustomType")

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        validated = validate_pg_type_name(self.pg_type)
        return replace(
            inner,
            pg_type=f"custom:{validated}",
            extension=self.extension or inner.extension,
        )


class TypeDecorator[PyT, WireT: PgValue]:
    """App-level Python <-> PostgreSQL type adapter attached via `Annotated[PyT, MyDecorator()]`."""

    impl: str = "text"

    def process_bind_param(self, value: PyT) -> WireT:
        raise NotImplementedError  # pragma: no cover

    def process_result_value(self, value: WireT) -> PyT:
        raise NotImplementedError  # pragma: no cover

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        pg_ty = validate_pg_type_name(self.impl, allow_custom_prefix=True)
        _reject_json_pg_type(pg_ty)
        return replace(inner, pg_type=pg_ty, type_decorator=self)


@dataclass(frozen=True, kw_only=True, slots=True)
class MaxLen:
    length: int

    def __init__(self, length: int) -> None:
        if not is_plain_int(length) or length <= 0:
            raise SchemaLintError(f"pg.MaxLen(...) must be a positive int, got {length!r}")
        object.__setattr__(self, "length", length)

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        if inner.pg_type != "text":
            raise SchemaLintError(
                f"pg.MaxLen({self.length}) only applies to str/TEXT columns, got {inner.pg_type!r}"
            )
        return replace(inner, pg_type=f"varchar({self.length})", max_length=self.length)


@dataclass(frozen=True, kw_only=True, slots=True)
class Numeric:
    precision: int
    scale: int | None = None

    def __init__(self, precision: int, scale: int | None = None) -> None:
        if not is_plain_int(precision) or precision < 1:
            raise SchemaLintError(f"pg.Numeric(precision=...) must be >= 1, got {precision!r}")
        if scale is not None and (not is_plain_int(scale) or scale < 0 or scale > precision):
            raise SchemaLintError(
                f"pg.Numeric({precision}, scale=...) requires 0 <= scale <= {precision}, "
                f"got {scale!r}"
            )
        object.__setattr__(self, "precision", precision)
        object.__setattr__(self, "scale", scale)

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        if inner.pg_type != "numeric":
            raise SchemaLintError(
                f"pg.Numeric({self.precision}) only applies to Decimal/NUMERIC columns, "
                f"got {inner.pg_type!r}"
            )
        pg_ty = (
            f"numeric({self.precision},{self.scale})"
            if self.scale is not None
            else f"numeric({self.precision})"
        )
        return replace(
            inner, pg_type=pg_ty, numeric_precision=self.precision, numeric_scale=self.scale
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Range[T]:
    lower: T | None = field(default=None, kw_only=False)
    upper: T | None = field(default=None, kw_only=False)
    lower_inc: bool = True
    upper_inc: bool = False
    empty: bool = False

    def __post_init__(self) -> None:
        if self.empty:
            object.__setattr__(self, "lower", None)
            object.__setattr__(self, "upper", None)
            object.__setattr__(self, "lower_inc", False)
            object.__setattr__(self, "upper_inc", False)


@dataclass(frozen=True, kw_only=True, slots=True)
class Collate:
    """`Annotated` metadata marker attaching a PostgreSQL `COLLATE` clause to a column."""

    name: str

    def __init__(self, name: str) -> None:
        if not isinstance(name, str):
            raise TypeError(f"pg.Collate name must be a str, got {type(name).__name__}")
        if "\0" in name:
            raise SchemaLintError(f"Invalid PostgreSQL collation identifier: {name!r}")
        object.__setattr__(self, "name", validate_qual_ident("collation", name))

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        return replace(inner, collation=self.name)

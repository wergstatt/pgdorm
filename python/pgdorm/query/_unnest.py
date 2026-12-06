from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import overload

from pgdorm._pgdorm import RustExpr, RustPgType
from pgdorm.model import Expr, PgValue, QueryBuildError, lit


@dataclass(frozen=True, kw_only=True, slots=True)
class UnnestCompileSpec:
    alias: str
    columns: list[str]
    column_types: list[RustPgType]
    column_arrays: list[list[PgValue]]


@dataclass(frozen=True, kw_only=True, slots=True)
class UnnestSource:
    """Typed inline `unnest($1::T[], ...) WITH ORDINALITY AS <alias>(..., ord)` relation."""

    alias: str = "u"
    columns: tuple[str, ...]
    column_types: tuple[RustPgType, ...]
    column_arrays: tuple[tuple[PgValue, ...], ...]

    def _to_compile_spec(self) -> UnnestCompileSpec:
        return UnnestCompileSpec(
            alias=self.alias,
            columns=list(self.columns),
            column_types=list(self.column_types),
            column_arrays=[list(arr) for arr in self.column_arrays],
        )

    def as_(self, alias: str) -> UnnestSource:
        if not alias or not alias.strip():
            raise QueryBuildError("UnnestSource.as_(alias) requires a non-empty alias")
        return replace(self, alias=alias)

    @property
    def ord(self) -> Expr[int]:
        return Expr(RustExpr.column("ord", self.alias), col_ref=(self.alias, "ord"))

    @overload
    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> Expr[R]: ...

    @overload
    def col(self, col_name: str, py_type: None = None) -> Expr[PgValue]: ...

    def col[R: PgValue](
        self, col_name: str, py_type: type[R] | None = None
    ) -> Expr[R] | Expr[PgValue]:
        _ = py_type
        if col_name != "ord" and col_name not in self.columns:
            raise QueryBuildError(
                f"Unknown column {col_name!r} on UnnestSource {self.alias!r}; "
                f"available columns: {(*self.columns, 'ord')}"
            )
        return Expr(RustExpr.column(col_name, self.alias), col_ref=(self.alias, col_name))

    def __getattr__(self, name: str) -> Expr[PgValue]:
        if name in self.columns:
            return Expr(RustExpr.column(name, self.alias), col_ref=(self.alias, name))
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


def _infer_col_type(col_name: str, values: Sequence[PgValue]) -> RustPgType:
    for v in values:
        if v is not None:
            pg_type = lit(v)._pg_type
            if pg_type is None:  # pragma: no cover - lit() always assigns _pg_type
                raise QueryBuildError(
                    f"Cannot infer PostgreSQL type for pg.unnest() column {col_name!r}"
                )
            return RustPgType.parse(pg_type)
    return RustPgType.parse("text")


def unnest(**cols: Sequence[PgValue]) -> UnnestSource:
    """Build a typed `unnest($1::T[], ...) WITH ORDINALITY` table source for `SELECT`/`JOIN`."""
    if not cols:
        raise QueryBuildError("pg.unnest(...) requires at least one column sequence")
    col_names: list[str] = []
    col_types: list[RustPgType] = []
    col_arrays: list[tuple[PgValue, ...]] = []
    expected_len: int | None = None
    for name, raw_vals in cols.items():
        if isinstance(raw_vals, (str, bytes, bytearray)) or not isinstance(raw_vals, Sequence):
            raise QueryBuildError(
                f"pg.unnest() column {name!r} expects a sequence of values, "
                f"got {type(raw_vals).__name__}"
            )
        vals = tuple(raw_vals)
        if expected_len is None:
            expected_len = len(vals)
        elif len(vals) != expected_len:
            raise QueryBuildError(
                f"pg.unnest() column {name!r} has length {len(vals)}, expected {expected_len}"
            )
        col_names.append(name)
        col_types.append(_infer_col_type(name, vals))
        col_arrays.append(vals)
    return UnnestSource(
        columns=tuple(col_names),
        column_types=tuple(col_types),
        column_arrays=tuple(col_arrays),
    )

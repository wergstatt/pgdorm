"""Migrate-only legacy expression escape hatches for binding unrepresentable PG catalog SQL."""

from pgdorm.model import (
    Check,
    Col,
    Generated,
    LegacyIndexExpr,
    LegacyWhere,
    PgValue,
    ServerDefault,
    make_legacy_check,
    make_legacy_default,
    make_legacy_generated,
)


def _require_sql(expr_sql: str, label: str) -> str:
    stripped = expr_sql.strip()
    if not stripped:
        raise ValueError(f"pgm.{label}(...) requires a non-empty SQL expression")
    return stripped


def legacy_check(expr_sql: str, *, enforced: bool = True) -> Check:
    """Wrap a legacy PostgreSQL CHECK predicate kept verbatim during assimilation."""
    return make_legacy_check(expr_sql, enforced=enforced)


def legacy_default(expr_sql: str) -> ServerDefault:
    """Wrap a legacy PostgreSQL column DEFAULT expression kept verbatim during assimilation."""
    return make_legacy_default(expr_sql)


def legacy_where(expr_sql: str) -> LegacyWhere:
    """Wrap a legacy PostgreSQL partial-index WHERE predicate kept verbatim during assimilation."""
    return LegacyWhere(expr_sql=_require_sql(expr_sql, "legacy_where"))


def legacy_index_expr(expr_sql: str) -> LegacyIndexExpr:
    """Wrap a legacy PostgreSQL functional index expression kept verbatim during assimilation."""
    return LegacyIndexExpr(expr_sql=_require_sql(expr_sql, "legacy_index_expr"))


def legacy_generated[T: PgValue](col: Col[T], expr_sql: str) -> Generated:
    """Wrap a legacy PostgreSQL GENERATED expression kept verbatim during assimilation."""
    return make_legacy_generated(col, expr_sql)

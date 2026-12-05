from pgdorm.enums import Volatility
from pgdorm.model import SchemaLintError

_NON_IMMUTABLE_SQL_MARKERS: tuple[str, ...] = (
    "unaccent(",
    "now(",
    "clock_timestamp(",
    "statement_timestamp(",
    "transaction_timestamp(",
    "random(",
    "gen_random_uuid(",
)


def resolve_effective_comment(comment: str | None, volatility_override: str | None) -> str | None:
    if volatility_override is None:
        return comment
    reason = volatility_override.strip()
    if not reason:
        raise SchemaLintError("volatility_override must be a non-empty reason string")
    if comment is None:
        return reason
    return f"{comment} (volatility override: {reason})"


def check_volatility_guardrail(
    *,
    qualified_name: str,
    volatility: Volatility,
    volatility_override: str | None,
    reads_table: bool,
    body_sql: str,
    called_fns: list[tuple[str, Volatility]],
) -> None:
    if volatility is not Volatility.IMMUTABLE or volatility_override is not None:
        return
    if reads_table:
        raise SchemaLintError(
            f"IMMUTABLE function {qualified_name!r} reads a table; "
            "use Volatility.STABLE or pass volatility_override='<reason>'"
        )
    for callee, callee_vol in called_fns:
        if callee_vol is not Volatility.IMMUTABLE:
            raise SchemaLintError(
                f"IMMUTABLE function {qualified_name!r} calls non-immutable function "
                f"{callee!r} ({callee_vol.value}); pass volatility_override='<reason>'"
            )
    lowered = body_sql.lower()
    for marker in _NON_IMMUTABLE_SQL_MARKERS:
        if marker in lowered:
            raise SchemaLintError(
                f"IMMUTABLE function {qualified_name!r} invokes non-immutable SQL function "
                f"{marker[:-1]!r}; pass volatility_override='<reason>'"
            )

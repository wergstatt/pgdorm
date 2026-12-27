"""PostgreSQL 18/19 built-in function catalog, volatility, nullability, and session guardrails."""

from dataclasses import dataclass

from pgdorm.model._expr._builtins_data import BUILTIN_GROUPS
from pgdorm.model._expr._errors import QueryBuildError


@dataclass(frozen=True, kw_only=True, slots=True)
class BuiltinFunc:
    """Metadata for a PostgreSQL built-in function (pg_catalog.pg_proc parity)."""

    name: str
    kind: str  # "scalar" | "aggregate" | "window" | "set_returning"
    volatility: str  # "immutable" | "stable" | "mixed_immutable_stable"
    nullability: str  # "never_null" | "always_can_be_null" | "strict_any_arg_null" | ...


SESSION_MUTATING_BUILTINS: frozenset[str] = frozenset(
    {
        "dblink_connect",
        "dblink_connect_u",
        "dblink_disconnect",
        "dblink_open",
        "dblink_close",
        "lo_close",
        "lo_creat",
        "lo_create",
        "lo_export",
        "lo_from_bytea",
        "lo_import",
        "lo_lseek",
        "lo_lseek64",
        "lo_open",
        "lo_put",
        "lo_truncate",
        "lo_truncate64",
        "lo_unlink",
        "lo_write",
        "loread",
        "lowrite",
        "pg_advisory_lock",
        "pg_advisory_lock_shared",
        "pg_advisory_unlock",
        "pg_advisory_unlock_all",
        "pg_advisory_unlock_shared",
        "pg_replication_origin_session_reset",
        "pg_replication_origin_session_setup",
        "pg_try_advisory_lock",
        "pg_try_advisory_lock_shared",
        "set_config",
        "setseed",
    }
)

DECEPTIVE_STABLE_BUILTINS: frozenset[str] = frozenset(
    {
        "pg_current_xact_id_if_assigned",
        "txid_current_if_assigned",
        "ts_rewrite",
    }
)

_BUILTIN_MAP: dict[str, BuiltinFunc] = {
    name: BuiltinFunc(name=name, kind=kind, volatility=vol, nullability=null)
    for kind, vol, null, packed in BUILTIN_GROUPS
    for name in packed.split()
}


def builtin_functions() -> tuple[BuiltinFunc, ...]:
    return tuple(_BUILTIN_MAP.values())


def lookup_builtin_func(name: str) -> BuiltinFunc | None:
    bare = name.rsplit(".", 1)[-1].lower()
    return _BUILTIN_MAP.get(bare)


def deceptive_stable_builtins() -> frozenset[str]:
    return DECEPTIVE_STABLE_BUILTINS


def session_mutating_builtins() -> frozenset[str]:
    return SESSION_MUTATING_BUILTINS


def is_session_mutating_builtin(name: str) -> bool:
    bare = name.rsplit(".", 1)[-1].lower()
    return bare in SESSION_MUTATING_BUILTINS


def validate_session_safe_func(name: str, args: tuple[object, ...]) -> None:
    bare = name.rsplit(".", 1)[-1].lower()
    if bare == "set_config":
        if len(args) >= 3 and args[2] is True:
            return
        raise QueryBuildError(
            "Session-scoped set_config(...) is forbidden (breaks connection pooling); "
            "pass is_local=True or use TxOptions(local_settings=...)."
        )
    if bare in SESSION_MUTATING_BUILTINS:
        raise QueryBuildError(
            f"Function {name!r} mutates session state and is forbidden inside pg.func(); "
            "use transaction-scoped alternatives (e.g. pg_advisory_xact_lock)."
        )


__all__ = [
    "DECEPTIVE_STABLE_BUILTINS",
    "SESSION_MUTATING_BUILTINS",
    "BuiltinFunc",
    "builtin_functions",
    "deceptive_stable_builtins",
    "is_session_mutating_builtin",
    "lookup_builtin_func",
    "session_mutating_builtins",
    "validate_session_safe_func",
]

from pgdorm.model import Expr, PgValue, lit
from pgdorm.query import Select, func, select_expr

type AdvisoryLockKey = str | int | tuple[int, int]

_INT32_MIN = -(1 << 31)
_INT32_MAX = (1 << 31) - 1
_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1


def _advisory_lock_fn(*, try_lock: bool, shared: bool) -> str:
    base = "pg_try_advisory_xact_lock" if try_lock else "pg_advisory_xact_lock"
    return f"{base}_shared" if shared else base


def _advisory_lock_args(key: AdvisoryLockKey) -> tuple[Expr[int], ...]:
    if isinstance(key, str):
        return (func("hashtextextended", key, lit(0, "int8"), returns=int),)
    if isinstance(key, int) and not isinstance(key, bool):
        if not (_INT64_MIN <= key <= _INT64_MAX):
            raise ValueError(f"Advisory lock integer key {key} out of 64-bit signed BIGINT range")
        return (lit(key, "int8"),)
    if (
        isinstance(key, tuple)
        and len(key) == 2
        and isinstance(key[0], int)
        and not isinstance(key[0], bool)
        and isinstance(key[1], int)
        and not isinstance(key[1], bool)
    ):
        k1, k2 = key
        if not (_INT32_MIN <= k1 <= _INT32_MAX and _INT32_MIN <= k2 <= _INT32_MAX):
            raise ValueError(f"Advisory lock pair {key!r} out of 32-bit signed INTEGER range")
        return (lit(k1, "int4"), lit(k2, "int4"))
    raise TypeError("Advisory lock key must be str, int (64-bit), or tuple[int, int] (32-bit pair)")


def build_advisory_xact_lock_query(
    key: AdvisoryLockKey, *, shared: bool = False
) -> Select[tuple[PgValue]]:
    fn = _advisory_lock_fn(try_lock=False, shared=shared)
    return select_expr(func(fn, *_advisory_lock_args(key)))


def build_try_advisory_xact_lock_query(
    key: AdvisoryLockKey, *, shared: bool = False
) -> Select[tuple[bool]]:
    fn = _advisory_lock_fn(try_lock=True, shared=shared)
    return select_expr(func(fn, *_advisory_lock_args(key), returns=bool))

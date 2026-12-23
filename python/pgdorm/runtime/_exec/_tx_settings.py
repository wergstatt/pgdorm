from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Protocol

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPool, RustSession, RustTx
from pgdorm.enums import IsolationLevel, _require_opt_enum
from pgdorm.model import Expr, Role, SettingBase, SettingValue, lit
from pgdorm.query import Executable, select_expr
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._exec._exec_helpers import exec_compiled_affected, exec_compiled_all
lazy from pgdorm.runtime._primitives import ExplainPlan


class LocalSettings(Protocol):
    """Covariant mapping view accepting `str` and typed `Setting[T]` GUC keys."""

    def items(self) -> Iterable[tuple[str | SettingBase, SettingValue]]: ...


_TX_TIMEOUT_FIELDS: tuple[str, ...] = (
    "statement_timeout",
    "lock_timeout",
    "idle_in_transaction_session_timeout",
)


def _format_tx_timeout(value: timedelta | None, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, timedelta):
        raise TypeError(f"{name} must be a datetime.timedelta, got {type(value).__name__}")
    if value <= timedelta(0):
        raise ValueError(f"{name} must be > 0, got {value!r}")
    return f"{max(1, round(value.total_seconds() * 1000))}ms"


@dataclass(frozen=True, kw_only=True, slots=True)
class TxOptions:
    """Transaction options for `Pool.transaction`, `read_transaction`, and `retry_transaction`."""

    isolation: IsolationLevel | None = None
    read_only: bool = False
    deferrable: bool = False
    local_settings: LocalSettings | None = None
    max_savepoints: int = 64
    role: Role | None = None
    statement_timeout: timedelta | None = None
    lock_timeout: timedelta | None = None
    idle_in_transaction_session_timeout: timedelta | None = None

    def __post_init__(self) -> None:
        _require_opt_enum(self.isolation, IsolationLevel, param="isolation")
        if self.deferrable and self.isolation is not IsolationLevel.SERIALIZABLE:
            raise ValueError(
                "deferrable=True requires isolation=IsolationLevel.SERIALIZABLE and read_only=True"
            )
        if (
            isinstance(self.max_savepoints, bool)
            or not isinstance(self.max_savepoints, int)
            or self.max_savepoints < 0
        ):
            raise ValueError(f"max_savepoints must be >= 0, got {self.max_savepoints!r}")
        for field_name in _TX_TIMEOUT_FIELDS:
            _format_tx_timeout(getattr(self, field_name), field_name)


def tx_timeout_pairs(options: TxOptions) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    for field_name in _TX_TIMEOUT_FIELDS:
        formatted = _format_tx_timeout(getattr(options, field_name), field_name)
        if formatted is not None:
            pairs.append((field_name, formatted))
    return tuple(pairs)


_DEFAULT_TX_OPTIONS = TxOptions()


@dataclass(frozen=True, kw_only=True, slots=True)
class ExplainOptions:
    """Options for `explain(stmt, options=ExplainOptions(...))` across pools and transactions."""

    disable_seqscan: bool = True
    analyze: bool = False
    buffers: bool = False
    generic_plan: bool = False
    local_settings: LocalSettings | None = None
    role: Role | None = None

    def __post_init__(self) -> None:
        if self.generic_plan and self.analyze:
            raise ValueError("explain() cannot combine generic_plan=True with analyze=True")


_DEFAULT_EXPLAIN_OPTIONS = ExplainOptions()


def _validate_resolved_tx_options(
    options: TxOptions, *, read_only: bool, role: Role | None, force_read_only: bool
) -> tuple[bool, Role | None]:
    if role is not None and options.role is not None:
        raise ValueError("Cannot pass role= both inside TxOptions and as a keyword argument.")
    eff_ro = True if force_read_only else (read_only or options.read_only)
    if options.deferrable and not eff_ro:
        raise ValueError(
            "deferrable=True requires isolation=IsolationLevel.SERIALIZABLE and read_only=True"
        )
    return eff_ro, (role if role is not None else options.role)


def resolve_tx_options(
    options: TxOptions | None,
    *,
    read_only: bool = False,
    role: Role | None = None,
    force_read_only: bool = False,
) -> TxOptions:
    """Merge ergonomic `read_only` / `role` overrides with an optional `TxOptions` dataclass."""
    if options is None:
        eff_ro = read_only or force_read_only
        return (
            _DEFAULT_TX_OPTIONS
            if not eff_ro and role is None
            else TxOptions(read_only=eff_ro, role=role)
        )
    if not isinstance(options, TxOptions):
        raise TypeError(f"options must be a TxOptions instance, got {type(options).__name__}")
    eff_ro, eff_role = _validate_resolved_tx_options(
        options, read_only=read_only, role=role, force_read_only=force_read_only
    )
    if eff_ro == options.read_only and eff_role is options.role:
        return options
    return replace(options, read_only=eff_ro, role=eff_role)


def _normalize_local_settings(
    local_settings: LocalSettings | None,
) -> list[tuple[str, str]] | None:
    if local_settings is None:
        return None
    out: list[tuple[str, str]] = []
    for key, val in local_settings.items():
        if isinstance(key, SettingBase):
            out.append((key.name, key._encode_raw(val)))
        elif isinstance(key, str):
            if not isinstance(val, str):
                raise TypeError(
                    f"local_settings[{key!r}] expects str, got {type(val).__name__}; "
                    "use pg.setting(name, type) for typed GUC values"
                )
            out.append((key, val))
        else:
            raise TypeError(f"local_settings key must be str or Setting, got {type(key).__name__}")
    return out or None


class _NormalizedSettings:
    """Pre-normalized GUC pairs satisfying `LocalSettings` without re-validating."""

    __slots__ = ("pairs",)

    def __init__(self, pairs: tuple[tuple[str, str], ...]) -> None:
        self.pairs = pairs

    def items(self) -> tuple[tuple[str, str], ...]:
        return self.pairs


def extract_active_role(pairs: Sequence[tuple[str, str]] | None) -> str | None:
    if not pairs:
        return None
    return next((val for key, val in pairs if key.strip().lower() == "role"), None)


async def run_explain_compiled(
    rust: RustPool | RustTx,
    compiled: RustCompiledQuery,
    options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
) -> ExplainPlan:
    raw_json = await rust.explain_compiled(
        compiled,
        disable_seqscan=options.disable_seqscan,
        analyze=options.analyze,
        buffers=options.buffers,
        generic_plan=options.generic_plan,
    )
    return ExplainPlan(compiled.sql, raw_json)


def validate_role(role: object) -> Role:
    if not isinstance(role, Role):
        raise TypeError(
            f"role must be a pg.Role instance, got {type(role).__name__} ({role!r}); "
            "declare roles via pg.Role(...)"
        )
    return role


def _check_timeout_conflicts(
    pairs: Sequence[tuple[str, str]],
    timeouts: Sequence[tuple[str, str]],
) -> None:
    if not timeouts:
        return
    timeout_keys = {k for k, _ in timeouts}
    for key, _ in pairs:
        low = key.strip().lower()
        if low in timeout_keys:
            raise ValueError(
                f"Cannot combine TxOptions.{low}=... with a {low!r} entry in local_settings."
            )


def prepare_tx_settings(
    local_settings: LocalSettings | None,
    *,
    role: Role | None = None,
    timeouts: Sequence[tuple[str, str]] = (),
) -> _NormalizedSettings | None:
    pairs = _normalize_local_settings(local_settings) or []
    for key, _ in pairs:
        if key.strip().lower() == "role":
            if role is None:
                raise ValueError(
                    "Cannot pass 'role' in local_settings; pass role=pg.Role(...) instead."
                )
            raise ValueError(
                "Cannot combine role=... with a 'role' entry in local_settings; pass role= alone."
            )
    _check_timeout_conflicts(pairs, timeouts)
    pairs = [*pairs, *timeouts]
    if role is None:
        return _NormalizedSettings(tuple(pairs)) if pairs else None
    validated = validate_role(role)
    if validated.required_settings:
        provided = {k.strip().lower() for k, _ in pairs}
        missing = sorted(
            s.name for s in validated.required_settings if s.name.lower() not in provided
        )
        if missing:
            raise ValueError(
                f"Role {validated.name!r} requires local_settings for {missing}; "
                "pass them in local_settings={...}"
            )
    return _NormalizedSettings((("role", validated.name), *pairs))


def merge_scoped_settings(
    base: tuple[tuple[str, str], ...],
    extra: LocalSettings | None,
    *,
    timeouts: Sequence[tuple[str, str]] = (),
) -> _NormalizedSettings:
    extra_pairs = _normalize_local_settings(extra) or []
    for key, _ in extra_pairs:
        if key.strip().lower() == "role":
            raise ValueError(
                "Cannot override 'role' inside a role-scoped pool view; "
                "call pool.as_role(...) on the root Pool instead."
            )
    _check_timeout_conflicts(extra_pairs, timeouts)
    if not extra_pairs and not timeouts:
        return _NormalizedSettings(base)
    merged: dict[str, tuple[str, str]] = {k.lower(): (k, v) for k, v in base}
    for key, val in (*extra_pairs, *timeouts):
        merged[key.lower()] = (key, val)
    return _NormalizedSettings(tuple(merged.values()))


def prepare_scoped_tx_options(
    base_settings: tuple[tuple[str, str], ...],
    options: TxOptions | None,
    *,
    read_only: bool = False,
    force_read_only: bool = False,
) -> TxOptions:
    resolved = resolve_tx_options(options, read_only=read_only, force_read_only=force_read_only)
    if resolved.role is not None:
        raise ValueError(
            "Cannot override 'role' inside a role-scoped pool view; "
            "call pool.as_role(...) on the root Pool instead."
        )
    merged = merge_scoped_settings(
        base_settings, resolved.local_settings, timeouts=tx_timeout_pairs(resolved)
    )
    return replace(resolved, local_settings=merged, role=None)


class Connection:
    """Single physical connection handle passed to `after_connect` callbacks."""

    __slots__ = ("_rust", "_search_path")

    def __init__(self, rust_session: RustSession, *, search_path: str | None = None) -> None:
        self._rust = rust_session
        self._search_path = search_path

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        return await exec_compiled_all(self._rust, stmt, search_path=self._search_path)

    async def execute(self, stmt: Executable[object]) -> int:
        return await exec_compiled_affected(self._rust, stmt, search_path=self._search_path)

    async def set_config(self, setting: str, value: str) -> None:
        expr: Expr[str] = Expr(
            RustExpr.func("set_config", [lit(setting)._rust, lit(value)._rust, lit(False)._rust])
        )
        compiled = compile_statement(select_expr(expr), search_path=self._search_path)
        await self._rust.execute_compiled(compiled)

"""Transaction local_settings, role scoping, and TxOptions resolution."""

import asyncio
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import timedelta

from pgdorm._compat import frozendict
from pgdorm.enums import IsolationLevel
from pgdorm.model import Role, Setting
from pgdorm.runtime._exec._compile_wire import COMMIT_WIRE_STMT, ROLLBACK_WIRE_STMT
from pgdorm.runtime._exec._exec_helpers import (
    COMMIT_SHIELD_GRACE_SECONDS,
    await_shielded_commit_task,
)
from pgdorm.runtime._exec._read_tx import ReadTransaction
from pgdorm.runtime._primitives import (
    LocalSettings,
    TransactionTimeoutError,
    TxOptions,
    reraise_commit_error,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _ScopedSettingsView:
    entries: tuple[tuple[str, str], ...]

    def items(self) -> tuple[tuple[str, str], ...]:
        return self.entries


def _tx_option_timeouts(options: TxOptions) -> tuple[tuple[str, str, timedelta | None], ...]:
    return (
        ("statement_timeout", "statement_timeout", options.statement_timeout),
        ("lock_timeout", "lock_timeout", options.lock_timeout),
        (
            "idle_in_transaction_session_timeout",
            "idle_in_transaction_session_timeout",
            options.idle_in_transaction_session_timeout,
        ),
    )


def _format_timeout_ms(td: timedelta) -> str:
    ms = math.ceil(td.total_seconds() * 1000.0)
    return f"{max(1, ms)}ms"


def _format_setting_value(setting: Setting[object], val: object) -> str:
    return setting.encode(val)


def _normalize_local_settings(
    settings: Mapping[object, object] | LocalSettings | None,
) -> list[tuple[str, str]] | None:
    if not settings:
        return None
    out: list[tuple[str, str]] = []
    for key, val in settings.items():
        if isinstance(key, Setting):
            out.append((key.name, _format_setting_value(key, val)))
        elif isinstance(key, str):
            if not isinstance(val, str):
                raise TypeError(
                    f"String local_setting {key!r} expects str, got {type(val).__name__}"
                )
            out.append((key, val))
        else:
            raise TypeError(f"local_settings key must be str or Setting, got {type(key).__name__}")
    return out


def _validate_role(role: object) -> Role:
    if not isinstance(role, Role):
        raise TypeError(
            f"role must be a pg.Role instance (use pg.Role(...)), got {type(role).__name__}"
        )
    return role


def prepare_tx_settings(
    local_settings: Mapping[object, object] | LocalSettings | None,
    *,
    role: object | None = None,
) -> frozendict[str, str] | None:
    """Normalize local_settings, enforce Role.required_settings, and place 'role' first."""
    norm = _normalize_local_settings(local_settings) or []
    has_role_key = any(k.lower() == "role" for k, _ in norm)
    if role is not None:
        valid_role = _validate_role(role)
        if has_role_key:
            raise ValueError("Cannot combine role= with 'role' in local_settings")
        provided_keys = {k for k, _ in norm}
        missing = [s.name for s in valid_role.required_settings if s.name not in provided_keys]
        if missing:
            raise ValueError(
                f"Role {valid_role.name!r} requires local_settings for: {', '.join(missing)}"
            )
        ordered = [("role", valid_role.name), *norm]
        return frozendict(ordered)
    if has_role_key:
        raise ValueError("Cannot pass 'role' in local_settings; use role=pg.Role(...) instead")
    return frozendict(norm) if norm else None


def merge_scoped_settings(
    base_settings: tuple[tuple[str, str], ...],
    extra: Mapping[object, object] | LocalSettings | None,
) -> _ScopedSettingsView:
    """Merge extra transaction local_settings onto a ScopedPool's base settings."""
    if not extra:
        return _ScopedSettingsView(entries=base_settings)
    norm_extra = _normalize_local_settings(extra) or []
    if any(k.lower() == "role" for k, _ in norm_extra):
        raise ValueError("Cannot override 'role' inside a ScopedPool/ScopedReadPool transaction")
    merged = {**dict(base_settings), **dict(norm_extra)}
    return _ScopedSettingsView(entries=tuple(merged.items()))


def resolve_tx_options(
    options: TxOptions | None,
    *,
    read_only: bool | None = None,
    role: object | None = None,
    force_read_only: bool = False,
) -> TxOptions:
    """Validate and merge TxOptions with explicit read_only/role arguments."""
    if options is not None and not isinstance(options, TxOptions):
        raise TypeError(f"options must be a TxOptions instance, got {type(options).__name__}")
    base = options or TxOptions()
    if base.role is not None and role is not None:
        raise ValueError("Cannot pass role= both inside TxOptions and as a keyword argument")
    eff_role = role if role is not None else base.role
    eff_ro = True if force_read_only else (read_only if read_only is not None else base.read_only)
    if base.deferrable and (
        base.isolation is not IsolationLevel.SERIALIZABLE or eff_ro is not True
    ):
        raise ValueError(
            "deferrable=True requires isolation=IsolationLevel.SERIALIZABLE and read_only=True"
        )
    return replace(base, read_only=eff_ro, role=eff_role)


def materialize_tx_local_settings(options: TxOptions) -> list[tuple[str, str]]:
    """Build ordered `[(guc_name, value), ...]` including role and typed timeouts."""
    if isinstance(options.local_settings, _ScopedSettingsView):
        pairs = list(options.local_settings.items())
    else:
        prepared = prepare_tx_settings(options.local_settings, role=options.role)
        pairs = list(prepared.items()) if prepared is not None else []
    existing_lower = {k.lower() for k, _ in pairs}
    for field_name, guc_name, td in _tx_option_timeouts(options):
        if td is not None:
            if guc_name in existing_lower:
                raise ValueError(
                    f"Cannot combine TxOptions.{field_name} with '{guc_name}' in local_settings"
                )
            pairs.append((guc_name, _format_timeout_ms(td)))
    return pairs


def prepare_scoped_tx_options(
    base_settings: tuple[tuple[str, str], ...],
    options: TxOptions | None,
    *,
    force_read_only: bool = False,
) -> TxOptions:
    """Merge ScopedPool base_settings into TxOptions while blocking role escalation."""
    if options is not None and not isinstance(options, TxOptions):
        raise TypeError(f"options must be a TxOptions instance, got {type(options).__name__}")
    base = options or TxOptions()
    if base.role is not None:
        raise ValueError("Cannot override 'role' inside a ScopedPool/ScopedReadPool transaction")
    extra_norm = _normalize_local_settings(base.local_settings) or []
    extra_lower = {k.lower() for k, _ in extra_norm}
    timeouts = _tx_option_timeouts(base)
    for field_name, guc_name, td in timeouts:
        if td is not None and guc_name in extra_lower:
            raise ValueError(
                f"Cannot combine TxOptions.{field_name} with '{guc_name}' in local_settings"
            )
    merged_map = dict(merge_scoped_settings(base_settings, base.local_settings).items())
    for _, guc_name, td in timeouts:
        if td is not None:
            merged_map[guc_name] = _format_timeout_ms(td)
    eff_ro = True if force_read_only else base.read_only
    return TxOptions(
        isolation=base.isolation,
        read_only=eff_ro,
        deferrable=base.deferrable,
        local_settings=_ScopedSettingsView(entries=tuple(merged_map.items())),
        max_savepoints=base.max_savepoints,
        timeout=base.timeout,
    )


async def _rollback_tx_on_exit(tx: ReadTransaction, *, unwinding: bool) -> None:
    tx._on_commit_cbs.clear()
    tx._pending_temp_tables.clear()
    tx._rolled_back = True
    if not tx._begun or tx._conn.is_closed or tx._conn.poisoned:
        return
    try:
        await tx._exec_raw([ROLLBACK_WIRE_STMT], enforce_deadline=False)
    except Exception:
        tx._conn.poisoned = True
        if not unwinding:
            raise
    except BaseException:
        tx._conn.poisoned = True
        raise


async def _commit_tx_on_exit(tx: ReadTransaction) -> None:
    if not tx._begun:
        return
    try:
        await tx._exec_raw([COMMIT_WIRE_STMT])
    except TransactionTimeoutError:
        tx._aborted = True
        raise
    except BaseException as exc:  # noqa: BLE001 — abort tx & promote COMMIT wire drops
        tx._aborted = True
        reraise_commit_error(exc)


async def _commit_tx_with_callbacks_shielded(
    tx: ReadTransaction,
    *,
    grace: float = COMMIT_SHIELD_GRACE_SECONDS,
) -> None:
    outcome = ["unknown"]

    async def _run() -> None:
        await _commit_tx_on_exit(tx)
        outcome[0] = "committed"
        await tx._finish_fused_commit()

    loop = asyncio.get_running_loop()
    task = loop.create_task(_run(), eager_start=True)
    await await_shielded_commit_task(task, outcome, grace=grace)

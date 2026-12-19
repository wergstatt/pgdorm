from collections.abc import Iterable, Sequence
from typing import Protocol

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPool, RustSession, RustTx
from pgdorm.model import Expr, Role, SettingBase, SettingValue, lit
from pgdorm.query import Executable, compile_statement, select_expr
from pgdorm.runtime._exec._exec_helpers import exec_compiled_affected, exec_compiled_all
from pgdorm.runtime._primitives import ExplainPlan


class LocalSettings(Protocol):
    """Covariant mapping view accepting `str` and typed `Setting[T]` GUC keys."""

    def items(self) -> Iterable[tuple[str | SettingBase, SettingValue]]: ...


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
    *,
    disable_seqscan: bool = True,
    analyze: bool = False,
    buffers: bool = False,
    generic_plan: bool = False,
) -> ExplainPlan:
    raw_json = await rust.explain_compiled(
        compiled,
        disable_seqscan=disable_seqscan,
        analyze=analyze,
        buffers=buffers,
        generic_plan=generic_plan,
    )
    return ExplainPlan(compiled.sql, raw_json)


def validate_role(role: object) -> Role:
    if not isinstance(role, Role):
        raise TypeError(
            f"role must be a pg.Role instance, got {type(role).__name__} ({role!r}); "
            "declare roles via pg.Role(...)"
        )
    return role


def prepare_tx_settings(
    local_settings: LocalSettings | None,
    *,
    role: Role | None = None,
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
    if role is None:
        return _NormalizedSettings(tuple(pairs)) if pairs else None
    validated = validate_role(role)
    return _NormalizedSettings((("role", validated.name), *pairs))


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

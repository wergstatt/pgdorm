"""Griffe-backed call-kwarg validator for `pgd.*`, `pgdm.*`, `pgdorm.testing`, and pool/tx/pipe."""

import ast
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache

import griffe

from _compat import frozendict
from api_index import module_exports, resolve_member

_SKIP_CALL_CLASSES = frozenset({"Table", "TypeTable", "Create", "Patch"})

_PG_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])(?:pgd|pgdorm)\.([A-Za-z_][A-Za-z0-9_]*)\(")
_PGM_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])(?:pgdm|pgdorm\.migrate)\.([A-Za-z_][A-Za-z0-9_]*)\(")
_PGT_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])(?:pgdt|pgdorm\.testing)\.([A-Za-z_][A-Za-z0-9_]*)\(")
_POOL_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])pool\.([a-z_][A-Za-z0-9_]*)\(")
_TX_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])tx\.([a-z_][A-Za-z0-9_]*)\(")
_PIPE_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])pipe\.([a-z_][A-Za-z0-9_]*)\(")
_BARE_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])([A-Za-z_][A-Za-z0-9_]*)\(")

_INSTANCE_CLASS_GROUPS: frozendict[str, tuple[str, ...]] = frozendict(
    {
        "pool": ("Pool", "ReadPool", "DualPool", "ScopedPool", "ScopedReadPool"),
        "tx": ("Transaction", "ReadTransaction"),
        "pipe": ("Pipeline", "ReadPipeline"),
    }
)
_KW_PARAM_KINDS = (
    griffe.ParameterKind.positional_or_keyword,
    griffe.ParameterKind.keyword_only,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class CallSig:
    """Accepted keyword-argument surface for a callable extracted statically via Griffe."""

    kwarg_names: frozenset[str]
    has_var_kw: bool


def merge_call_sigs(prev: CallSig | None, cur: CallSig) -> CallSig:
    """Union two overload/inherited `CallSig` definitions."""
    if prev is None:
        return cur
    return CallSig(
        kwarg_names=prev.kwarg_names | cur.kwarg_names,
        has_var_kw=prev.has_var_kw or cur.has_var_kw,
    )


def _is_staticmethod(fn: griffe.Function) -> bool:
    return any(str(dec.callable_path).endswith("staticmethod") for dec in fn.decorators)


def _has_init_false_dataclass(cls: griffe.Class) -> bool:
    return any(
        str(dec.callable_path).endswith("dataclass") and "init=False" in str(dec.value)
        for dec in cls.decorators
    )


def call_sig_from_function(fn: griffe.Function, *, is_method: bool) -> CallSig:
    """Extract accepted keyword-argument names from a Griffe `Function` (including overloads)."""
    names: set[str] = set()
    has_var_kw = False
    for sig in fn.overloads or [fn]:
        params = list(sig.parameters)
        if is_method and not _is_staticmethod(sig) and params:
            params = params[1:]
        for param in params:
            if param.kind in _KW_PARAM_KINDS:
                names.add(param.name)
            elif param.kind is griffe.ParameterKind.var_keyword:
                has_var_kw = True
    return CallSig(kwarg_names=frozenset(names), has_var_kw=has_var_kw)


def _find_inherited_init(cls: griffe.Class) -> griffe.Function | None:
    for base in cls.resolved_bases:
        if not isinstance(base, griffe.Class):
            continue
        init = base.members.get("__init__")
        if isinstance(init, griffe.Function) and init.lineno is not None:
            return init
        if (found := _find_inherited_init(base)) is not None:
            return found
    return None


def _sig_from_class(cls: griffe.Class) -> CallSig | None:
    if cls.name in _SKIP_CALL_CLASSES:
        return None
    init = cls.members.get("__init__")
    if isinstance(init, griffe.Function):
        if init.lineno is None and _has_init_false_dataclass(cls):
            inherited = _find_inherited_init(cls)
            if inherited is not None:
                return call_sig_from_function(inherited, is_method=True)
        return call_sig_from_function(init, is_method=True)
    return None


def _resolve_symbol_sig(mod_name: str, sym: str) -> CallSig | None:
    try:
        _, target = resolve_member(mod_name, sym)
    except ValueError:
        return None
    if isinstance(target, griffe.Function):
        return call_sig_from_function(target, is_method=False)
    if isinstance(target, griffe.Class):
        return _sig_from_class(target)
    return None


@cache
def _module_call_sigs() -> frozendict[str, frozendict[str, CallSig]]:
    result: dict[str, frozendict[str, CallSig]] = {}
    for mod_name in ("pgdorm", "pgdorm.migrate", "pgdorm.testing"):
        sigs: dict[str, CallSig] = {}
        for sym in sorted(module_exports(mod_name)):
            if (sig := _resolve_symbol_sig(mod_name, sym)) is not None:
                sigs[sym] = sig
        result[mod_name] = frozendict(sigs)
    return frozendict(result)


def extract_call_kwargs(snippet: str, lparen_idx: int) -> tuple[str, ...]:
    """Parse balanced `(…)` starting at `lparen_idx` and return explicit keyword arg names."""
    depth = 0
    end_idx = -1
    for idx in range(lparen_idx, len(snippet)):
        ch = snippet[idx]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                end_idx = idx
                break
    if end_idx < 0:
        return ()
    try:
        expr = ast.parse(f"_f{snippet[lparen_idx : end_idx + 1]}", mode="eval").body
    except SyntaxError:
        return ()
    if not isinstance(expr, ast.Call):
        return ()
    return tuple(kw.arg for kw in expr.keywords if kw.arg is not None)


def _validate_sig(
    rel: str,
    label: str,
    sig: CallSig | None,
    snippet: str,
    lparen_idx: int,
) -> list[str]:
    if sig is None or sig.has_var_kw:
        return []
    return [
        f"{rel}: prose passes unknown kwarg `{kw}=` to `{label}(...)`"
        for kw in extract_call_kwargs(snippet, lparen_idx)
        if kw not in sig.kwarg_names
    ]


def _merged_instance_sig(
    prefix: str,
    method: str,
    orm_members: Mapping[str, Mapping[str, CallSig | None]],
) -> CallSig | None:
    merged: CallSig | None = None
    for cls_name in _INSTANCE_CLASS_GROUPS[prefix]:
        members = orm_members.get(cls_name)
        if members is None or method not in members:
            continue
        sig = members[method]
        if sig is not None:
            merged = merge_call_sigs(merged, sig)
    return merged


def check_prose_call_kwargs(
    rel: str,
    snippet: str,
    orm_members: Mapping[str, Mapping[str, CallSig | None]],
) -> list[str]:
    """Validate kwargs for `pgd.*`, `pgdm.*`, `pgdorm.testing`, and `pool`/`tx`/`pipe` calls."""
    mod_sigs = _module_call_sigs()
    errors: list[str] = []
    mod_checks: tuple[tuple[re.Pattern[str], str, str], ...] = (
        (_PG_CALL_RE, "pgdorm", "pgd."),
        (_PGM_CALL_RE, "pgdorm.migrate", "pgdm."),
        (_PGT_CALL_RE, "pgdorm.testing", "pgt."),
    )
    for pat, mod_name, prefix in mod_checks:
        sigs = mod_sigs[mod_name]
        for match in pat.finditer(snippet):
            sym = match.group(1)
            errors.extend(
                _validate_sig(rel, f"{prefix}{sym}", sigs.get(sym), snippet, match.end() - 1)
            )

    testing_sigs = mod_sigs["pgdorm.testing"]
    for match in _BARE_CALL_RE.finditer(snippet):
        sym = match.group(1)
        if sym in testing_sigs:
            errors.extend(_validate_sig(rel, sym, testing_sigs[sym], snippet, match.end() - 1))

    inst_checks: tuple[tuple[re.Pattern[str], str], ...] = (
        (_POOL_CALL_RE, "pool"),
        (_TX_CALL_RE, "tx"),
        (_PIPE_CALL_RE, "pipe"),
    )
    for pat, prefix in inst_checks:
        for match in pat.finditer(snippet):
            method = match.group(1)
            sig = _merged_instance_sig(prefix, method, orm_members)
            errors.extend(_validate_sig(rel, f"{prefix}.{method}", sig, snippet, match.end() - 1))
    return errors

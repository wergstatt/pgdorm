"""Wheel-free AST call-kwarg validator for `pg.*`, `pgm.*`, `pgdorm.testing`, and pool/tx/pipe."""

import ast
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache

from _compat import frozendict
from docsgen.reference_check import collect_public_exports
from docsgen.sig_sync import resolve_symbol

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


@dataclass(frozen=True, kw_only=True, slots=True)
class CallSig:
    """Accepted keyword-argument surface for a callable extracted purely via AST."""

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


def _is_staticmethod(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in fn.decorator_list)


def _is_overload(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(
        (isinstance(d, ast.Name) and d.id == "overload")
        or (isinstance(d, ast.Attribute) and d.attr == "overload")
        for d in fn.decorator_list
    )


def _extract_fn_sig(fn: ast.FunctionDef | ast.AsyncFunctionDef, *, is_method: bool) -> CallSig:
    args = fn.args.args[1:] if (is_method and not _is_staticmethod(fn)) else fn.args.args
    names = {a.arg for a in args} | {a.arg for a in fn.args.kwonlyargs}
    return CallSig(kwarg_names=frozenset(names), has_var_kw=fn.args.kwarg is not None)


def _sig_from_funcs(
    fns: Sequence[ast.FunctionDef | ast.AsyncFunctionDef], *, is_method: bool
) -> CallSig | None:
    overloads = [f for f in fns if _is_overload(f)]
    targets = overloads or [fns[-1]]
    merged: CallSig | None = None
    for fn in targets:
        merged = merge_call_sigs(merged, _extract_fn_sig(fn, is_method=is_method))
    return merged


def _is_dataclass(cls_node: ast.ClassDef) -> bool:
    for dec in cls_node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if (isinstance(target, ast.Name) and target.id == "dataclass") or (
            isinstance(target, ast.Attribute) and target.attr == "dataclass"
        ):
            return True
    return False


def _is_classvar_ann(ann: ast.expr) -> bool:
    target = ann.value if isinstance(ann, ast.Subscript) else ann
    return (isinstance(target, ast.Name) and target.id == "ClassVar") or (
        isinstance(target, ast.Attribute) and target.attr == "ClassVar"
    )


def _is_field_init_false(value: ast.expr | None) -> bool:
    if not isinstance(value, ast.Call):
        return False
    return any(
        kw.arg == "init" and isinstance(kw.value, ast.Constant) and kw.value.value is False
        for kw in value.keywords
    )


def _sig_from_class(cls_node: ast.ClassDef) -> CallSig | None:
    if cls_node.name in _SKIP_CALL_CLASSES:
        return None
    inits = [
        item
        for item in cls_node.body
        if isinstance(item, ast.FunctionDef) and item.name == "__init__"
    ]
    if inits:
        return _sig_from_funcs(inits, is_method=True)
    if not _is_dataclass(cls_node):
        return None
    fields: set[str] = set()
    for item in cls_node.body:
        if (
            isinstance(item, ast.AnnAssign)
            and isinstance(item.target, ast.Name)
            and not item.target.id.startswith("_")
            and not _is_classvar_ann(item.annotation)
            and not _is_field_init_false(item.value)
        ):
            fields.add(item.target.id)
    return CallSig(kwarg_names=frozenset(fields), has_var_kw=False)


def _resolve_symbol_sig(mod_name: str, sym: str) -> CallSig | None:
    try:
        _, _, defs = resolve_symbol(mod_name, sym)
    except ValueError:
        return None
    fns = [d for d in defs if isinstance(d, ast.FunctionDef | ast.AsyncFunctionDef)]
    if fns:
        return _sig_from_funcs(fns, is_method=False)
    cls = next((d for d in defs if isinstance(d, ast.ClassDef)), None)
    if cls is not None:
        return _sig_from_class(cls)
    return None


@cache
def _module_call_sigs() -> frozendict[str, frozendict[str, CallSig]]:
    exports = collect_public_exports(("pgdorm", "pgdorm.migrate", "pgdorm.testing"))
    result: dict[str, frozendict[str, CallSig]] = {}
    for mod_name, syms in exports.items():
        sigs: dict[str, CallSig] = {}
        for sym in sorted(syms):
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
    """Validate call kwargs for `pg.*`, `pgm.*`, `pgdorm.testing`, and `pool`/`tx`/`pipe` calls."""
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

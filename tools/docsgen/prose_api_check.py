"""Wheel-free AST checker verifying prose API mentions (`pg.*`, `pgm.*`, `pool.*`, `tx.*`)."""

import ast
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from docsgen.paths import REPO_ROOT

_PGDORM_DIR = REPO_ROOT / "python" / "pgdorm"
_FENCED_RE = re.compile(r"^```.*?^```", re.DOTALL | re.MULTILINE)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")

_PG_ATTR_RE = re.compile(r"(?<![A-Za-z0-9_.])pg\.([A-Za-z_][A-Za-z0-9_]*)")
_PGM_ATTR_RE = re.compile(r"(?<![A-Za-z0-9_.])pgm\.([A-Za-z_][A-Za-z0-9_]*)")
_POOL_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])pool\.([A-Za-z_][A-Za-z0-9_]*)\(")
_TX_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])tx\.([A-Za-z_][A-Za-z0-9_]*)\(")
_ALLOW_CALL_RE = re.compile(r"\.(allow_[a-z0-9_]+)\(")
_CAPWORD_RE = re.compile(r"\b([A-Z][a-z]+[A-Z][A-Za-z0-9]*)\b")
_ORM_CLASSES = frozenset(
    {
        "Col",
        "Expr",
        "Select",
        "Insert",
        "InsertMany",
        "InsertFromSelect",
        "Update",
        "Delete",
        "Merge",
        "Pool",
        "ReadPool",
        "Transaction",
        "ReadTransaction",
        "Pipeline",
    }
)
_ORM_ATTR_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(" + "|".join(sorted(_ORM_CLASSES)) + r")\.([a-z_][A-Za-z0-9_]*)"
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _MethodSig:
    kwarg_names: frozenset[str]
    has_var_kw: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class _ClassInfo:
    bases: tuple[str, ...]
    members: frozendict[str, _MethodSig | None]


# Retired / nonexistent table or error names that must never reappear in prose.
_RETIRED_PROSE_NAMES = frozenset({"DeskNote", "DormBadge", "TuskStay", "MigrationLeaseError"})

# Unsupported / removed feature tokens that must never appear in `docs/**/*.md`.
_REMOVED_FEATURE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("[arrow]", re.compile(re.escape("[arrow]"))),
    ("joined=True", re.compile(r"\bjoined=True\b")),
    ("pgdorm adopt", re.compile(r"\bpgdorm adopt\b")),
    ("pgdorm rollback", re.compile(r"\bpgdorm rollback\b")),
    ("pgdorm objects", re.compile(r"\bpgdorm objects\b")),
    ("sync_object_mirror", re.compile(r"\bsync_object_mirror\b")),
    ("check_object_mirror", re.compile(r"\bcheck_object_mirror\b")),
    ("QualifyClause", re.compile(r"\bQualifyClause\b")),
    ("19 variants", re.compile(r"\b19 variants\b")),
    ("TemporalPrimaryKey", re.compile(r"\bTemporalPrimaryKey\b")),
    ("split_load", re.compile(r"\bsplit_load\b")),
    ("nested_json", re.compile(r"\bnested_json\b")),
    ("stage_arrow", re.compile(r"\bstage_arrow\b")),
    ("copy_to_arrow", re.compile(r"\bcopy_to_arrow\b")),
    ("StayPreferences", re.compile(r"\bStayPreferences\b")),
    ("typed PL/pgSQL trigger", re.compile(re.escape("typed PL/pgSQL trigger"))),
    ("shifts & triggers", re.compile(re.escape("shifts & triggers"))),
    ("--offline", re.compile(r"(?<![A-Za-z0-9-])--offline\b")),
)
_BENCHMARK_SLUG_EXEMPT = frozenset({"split_load"})

# Documented intentionally non-existent APIs (e.g. "pg.raw does not exist") or generic placeholders.
_FORBIDDEN_EXAMPLES_PG = frozenset({"raw", "sql", "RunSql", "text", "fn", "foo", "bar", "name"})
_FORBIDDEN_EXAMPLES_PGM = frozenset({"RunSql", "raw", "sql", "name"})
_FORBIDDEN_EXAMPLES_EXEC = frozenset({"query_raw", "execute_raw", "raw", "sql", "name"})


def _parse_all(path: Path) -> frozenset[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    _collect_str_constants(node.value, names)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "__all__"
            and node.value is not None
        ):
            _collect_str_constants(node.value, names)
    return frozenset(names)


def _collect_str_constants(node: ast.expr, out: set[str]) -> None:
    if isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                out.add(elt.value)


def _public_methods_of_class(cls_node: ast.ClassDef) -> set[str]:
    return {
        item.name
        for item in cls_node.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not item.name.startswith("_")
    }


def _collect_class_methods(paths: tuple[Path, ...], class_names: frozenset[str]) -> frozenset[str]:
    methods: set[str] = set()
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name in class_names:
                methods |= _public_methods_of_class(node)
    return frozenset(methods)


def _collect_allow_methods() -> frozenset[str]:
    found: set[str] = set()
    for path in _PGDORM_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
                "allow_"
            ):
                found.add(node.name)
    return frozenset(found)


@lru_cache(maxsize=1)
def _public_surface() -> tuple[
    frozenset[str], frozenset[str], frozenset[str], frozenset[str], frozenset[str]
]:
    pg_all = _parse_all(_PGDORM_DIR / "__init__.py") | {"enums", "migrate", "testing", "typing"}
    pgm_all = _parse_all(_PGDORM_DIR / "migrate" / "__init__.py") | {"enums"}
    exec_files = tuple(sorted((_PGDORM_DIR / "runtime").glob("*.py")))
    base_exec = _collect_class_methods(exec_files, frozenset({"_ReadExecutor", "_WriteExecutor"}))
    pool_methods = base_exec | _collect_class_methods(exec_files, frozenset({"ReadPool", "Pool"}))
    tx_methods = base_exec | _collect_class_methods(
        exec_files, frozenset({"ReadTransaction", "Transaction"})
    )
    allow_methods = _collect_allow_methods()
    return pg_all, pgm_all, pool_methods, tx_methods, allow_methods


def _check_snippet(
    rel: str,
    snippet: str,
    surface: tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str], frozenset[str]],
) -> list[str]:
    pg_all, pgm_all, pool_methods, tx_methods, allow_methods = surface
    errors: list[str] = []
    checks: tuple[tuple[re.Pattern[str], frozenset[str], frozenset[str], str], ...] = (
        (_PG_ATTR_RE, pg_all, _FORBIDDEN_EXAMPLES_PG, "pg."),
        (_PGM_ATTR_RE, pgm_all, _FORBIDDEN_EXAMPLES_PGM, "pgm."),
        (_POOL_CALL_RE, pool_methods, _FORBIDDEN_EXAMPLES_EXEC, "pool."),
        (_TX_CALL_RE, tx_methods, _FORBIDDEN_EXAMPLES_EXEC, "tx."),
        (_ALLOW_CALL_RE, allow_methods, frozenset(), "."),
    )
    for pattern, valid, allowed_missing, prefix in checks:
        for match in pattern.finditer(snippet):
            name = match.group(1)
            if name not in valid and name not in allowed_missing:
                errors.append(f"{rel}: prose references unknown API `{prefix}{name}`")
    return errors


def _base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        return node.value.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_staticmethod(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in fn.decorator_list)


def _extract_method_sig(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> _MethodSig:
    pos_args = fn.args.args if _is_staticmethod(fn) else fn.args.args[1:]
    names = {a.arg for a in pos_args} | {a.arg for a in fn.args.kwonlyargs}
    return _MethodSig(kwarg_names=frozenset(names), has_var_kw=fn.args.kwarg is not None)


def _merge_sig(prev: _MethodSig | None, cur: _MethodSig) -> _MethodSig:
    if prev is None:
        return cur
    return _MethodSig(
        kwarg_names=prev.kwarg_names | cur.kwarg_names,
        has_var_kw=prev.has_var_kw or cur.has_var_kw,
    )


def _parse_class_info(cls_node: ast.ClassDef) -> _ClassInfo:
    bases = tuple(b for expr in cls_node.bases if (b := _base_name(expr)) is not None)
    members: dict[str, _MethodSig | None] = {}
    for item in cls_node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith(
            "_"
        ):
            members[item.name] = _merge_sig(members.get(item.name), _extract_method_sig(item))
        elif (
            isinstance(item, ast.AnnAssign)
            and isinstance(item.target, ast.Name)
            and not item.target.id.startswith("_")
        ):
            members.setdefault(item.target.id, None)
    return _ClassInfo(bases=bases, members=frozendict(members))


def _resolve_class_members(
    raw: dict[str, _ClassInfo], cls_name: str
) -> frozendict[str, _MethodSig | None]:
    merged: dict[str, _MethodSig | None] = {}
    stack = [cls_name]
    visited: set[str] = set()
    while stack:
        cur = stack.pop()
        if cur in visited or cur not in raw:
            continue
        visited.add(cur)
        info = raw[cur]
        for name, sig in info.members.items():
            merged.setdefault(name, sig)
        stack.extend(reversed(info.bases))
    return frozendict(merged)


@lru_cache(maxsize=1)
def _orm_class_members() -> frozendict[str, frozendict[str, _MethodSig | None]]:
    raw: dict[str, _ClassInfo] = {}
    for path in sorted(_PGDORM_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                raw[node.name] = _parse_class_info(node)
    return frozendict({name: _resolve_class_members(raw, name) for name in sorted(_ORM_CLASSES)})


def _extract_call_kwargs(snippet: str, lparen_idx: int) -> tuple[str, ...]:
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
    call_src = f"_f{snippet[lparen_idx : end_idx + 1]}"
    try:
        expr = ast.parse(call_src, mode="eval").body
    except SyntaxError:
        return ()
    if not isinstance(expr, ast.Call):
        return ()
    return tuple(kw.arg for kw in expr.keywords if kw.arg is not None)


def _check_orm_methods(rel: str, snippet: str) -> list[str]:
    members_by_cls = _orm_class_members()
    errors: list[str] = []
    for match in _ORM_ATTR_RE.finditer(snippet):
        cls_name, attr_name = match.group(1), match.group(2)
        members = members_by_cls.get(cls_name)
        if members is None:
            continue
        if attr_name not in members:
            errors.append(f"{rel}: prose references unknown ORM member `{cls_name}.{attr_name}`")
            continue
        sig = members[attr_name]
        end = match.end()
        if sig is None or sig.has_var_kw or end >= len(snippet) or snippet[end] != "(":
            continue
        for kw in _extract_call_kwargs(snippet, end):
            if kw not in sig.kwarg_names:
                errors.append(
                    f"{rel}: prose passes unknown kwarg `{kw}=` to `{cls_name}.{attr_name}(...)`"
                )
    return errors


def check_removed_feature_prose(src: Path, text: str) -> list[str]:
    """Flag dead removed-feature tokens across `docs/**/*.md` (excluding HTML comments)."""
    rel = src.relative_to(REPO_ROOT).as_posix()
    if not rel.startswith("docs/"):
        return []
    body = _HTML_COMMENT_RE.sub("", text)
    is_bench_doc = rel.startswith("docs/benchmarks/")
    errors: list[str] = []
    for label, pattern in _REMOVED_FEATURE_PATTERNS:
        if is_bench_doc and label in _BENCHMARK_SLUG_EXEMPT:
            continue
        if pattern.search(body):
            errors.append(f"{rel}: docs reference removed feature `{label}`")
    return errors


def check_prose_api_names(src: Path, text: str) -> list[str]:
    """Verify inline-code `pg.*`, `pgm.*`, `pool.*(`, `tx.*(`, `.allow_*(`, and ORM methods."""
    rel = src.relative_to(REPO_ROOT).as_posix()
    prose = _FENCED_RE.sub("", text)
    surface = _public_surface()
    seen: set[str] = set()
    errors: list[str] = []
    for match in _INLINE_CODE_RE.finditer(prose):
        snippet = match.group(1)
        for err in (*_check_snippet(rel, snippet, surface), *_check_orm_methods(rel, snippet)):
            if err not in seen:
                seen.add(err)
                errors.append(err)
        for cap in _CAPWORD_RE.finditer(snippet):
            word = cap.group(1)
            if word in _RETIRED_PROSE_NAMES:
                err = f"{rel}: prose references retired/unknown symbol `{word}`"
                if err not in seen:
                    seen.add(err)
                    errors.append(err)
    errors.extend(check_removed_feature_prose(src, text))
    return errors


def check_readme_prose() -> list[str]:
    """Read-only API prose validation for root `README.md` (never writes to `README.md`)."""
    readme = REPO_ROOT / "README.md"
    if not readme.is_file():
        return []
    return check_prose_api_names(readme, readme.read_text(encoding="utf-8"))


def check_hazard_suggestions() -> list[str]:
    """Verify `pg.*` / `pgm.*` mentions inside migration hazard `suggestion=` literals."""
    surface = _public_surface()
    errors: list[str] = []
    migrate_dir = _PGDORM_DIR / "migrate"
    for path in sorted(migrate_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if (
                    kw.arg == "suggestion"
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                ):
                    errors.extend(_check_snippet(rel, kw.value.value, surface))
    return errors

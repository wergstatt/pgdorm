"""Griffe-backed checker verifying prose API mentions (`pgd.*`, `pgdm.*`, `pool.*`, `tx.*`)."""

import ast
import re
from functools import lru_cache
from pathlib import Path

import griffe

from _compat import frozendict
from api_index import find_classes, iter_package_functions, module_exports, unwrap_alias
from docsgen.paths import REPO_ROOT
from docsgen.prose_sig_check import (
    CallSig,
    call_sig_from_function,
    check_prose_call_kwargs,
    extract_call_kwargs,
)

_PGDORM_DIR = REPO_ROOT / "python" / "pgdorm"
_FENCED_RE = re.compile(r"^```.*?^```", re.DOTALL | re.MULTILINE)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")

_PG_ATTR_RE = re.compile(r"(?<![A-Za-z0-9_.])pgd\.([A-Za-z_][A-Za-z0-9_]*)")
_PG_SUBNS_ATTR_RE = re.compile(
    r"(?<![A-Za-z0-9_.])pgd\.(enums|errors|fn|types)\.([A-Za-z_][A-Za-z0-9_]*)"
)
_PGM_ATTR_RE = re.compile(r"(?<![A-Za-z0-9_.])pgdm\.([A-Za-z_][A-Za-z0-9_]*)")
_POOL_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])pool\.([A-Za-z_][A-Za-z0-9_]*)\(")
_TX_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])tx\.([A-Za-z_][A-Za-z0-9_]*)\(")
_PIPE_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])pipe\.([A-Za-z_][A-Za-z0-9_]*)\(")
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
        "DualPool",
        "ScopedPool",
        "ScopedReadPool",
        "Transaction",
        "ReadTransaction",
        "Pipeline",
        "ReadPipeline",
    }
)
_ORM_ATTR_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(" + "|".join(sorted(_ORM_CLASSES)) + r")\.([a-z_][A-Za-z0-9_]*)"
)

# Retired / nonexistent table or error names that must never reappear in prose.
_RETIRED_PROSE_NAMES = frozenset({"DeskNote", "DormBadge", "TuskStay", "MigrationLeaseError"})

# Unsupported / removed feature tokens that must never appear in `docs/**/*.md`.
_REMOVED_FEATURE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("[arrow]", re.compile(re.escape("[arrow]"))),
    ("joined=True", re.compile(r"\bjoined=True\b")),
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
    ("pgdorm plan --offline", re.compile(r"\bpgdorm plan --offline\b")),
)
_BENCHMARK_SLUG_EXEMPT = frozenset({"split_load"})

# Documented intentionally non-existent APIs (e.g. "pgd.raw does not exist") or placeholders.
_FORBIDDEN_EXAMPLES_PG = frozenset({"raw", "sql", "RunSql", "text", "foo", "bar", "name"})
_FORBIDDEN_EXAMPLES_PGM = frozenset({"RunSql", "raw", "sql", "name"})
_FORBIDDEN_EXAMPLES_EXEC = frozenset({"query_raw", "execute_raw", "raw", "sql", "name"})


def _public_class_members(cls: griffe.Class) -> frozendict[str, CallSig | None]:
    members: dict[str, CallSig | None] = {}
    for name, member in cls.all_members.items():
        if name.startswith("_"):
            continue
        target = unwrap_alias(member)
        if isinstance(target, griffe.Function):
            members[name] = call_sig_from_function(target, is_method=True)
        else:
            members.setdefault(name, None)
    return frozendict(members)


def _collect_class_methods(class_names: frozenset[str]) -> frozenset[str]:
    classes = find_classes()
    methods: set[str] = set()
    for name in class_names:
        if (cls := classes.get(name)) is not None:
            methods.update(k for k in cls.all_members if not k.startswith("_"))
    return frozenset(methods)


def _collect_allow_methods() -> frozenset[str]:
    return frozenset(fn.name for fn in iter_package_functions() if fn.name.startswith("allow_"))


@lru_cache(maxsize=1)
def _public_surface() -> tuple[
    frozenset[str],
    frozenset[str],
    frozenset[str],
    frozenset[str],
    frozenset[str],
    frozenset[str],
]:
    pg_all = module_exports("pgdorm") | {"enums", "migrate", "testing", "typing"}
    pgm_all = module_exports("pgdorm.migrate") | {"enums"}
    pool_methods = _collect_class_methods(
        frozenset({"ReadPool", "Pool", "DualPool", "ScopedPool", "ScopedReadPool"})
    )
    tx_methods = _collect_class_methods(frozenset({"ReadTransaction", "Transaction"}))
    pipe_methods = _collect_class_methods(frozenset({"ReadPipeline", "Pipeline"}))
    allow_methods = _collect_allow_methods()
    return pg_all, pgm_all, pool_methods, tx_methods, pipe_methods, allow_methods


@lru_cache(maxsize=1)
def _subns_exports() -> frozendict[str, frozenset[str]]:
    return frozendict(
        {sub: module_exports(f"pgdorm.{sub}") for sub in ("enums", "errors", "fn", "types")}
    )


def _check_snippet(
    rel: str,
    snippet: str,
    surface: tuple[
        frozenset[str],
        frozenset[str],
        frozenset[str],
        frozenset[str],
        frozenset[str],
        frozenset[str],
    ],
) -> list[str]:
    pg_all, pgm_all, pool_methods, tx_methods, pipe_methods, allow_methods = surface
    errors: list[str] = []
    checks: tuple[tuple[re.Pattern[str], frozenset[str], frozenset[str], str], ...] = (
        (_PG_ATTR_RE, pg_all, _FORBIDDEN_EXAMPLES_PG, "pgd."),
        (_PGM_ATTR_RE, pgm_all, _FORBIDDEN_EXAMPLES_PGM, "pgdm."),
        (_POOL_CALL_RE, pool_methods, _FORBIDDEN_EXAMPLES_EXEC, "pool."),
        (_TX_CALL_RE, tx_methods, _FORBIDDEN_EXAMPLES_EXEC, "tx."),
        (_PIPE_CALL_RE, pipe_methods, _FORBIDDEN_EXAMPLES_EXEC, "pipe."),
        (_ALLOW_CALL_RE, allow_methods, frozenset(), "."),
    )
    for pattern, valid, allowed_missing, prefix in checks:
        for match in pattern.finditer(snippet):
            name = match.group(1)
            if name not in valid and name not in allowed_missing:
                errors.append(f"{rel}: prose references unknown API `{prefix}{name}`")
    subns_map = _subns_exports()
    for match in _PG_SUBNS_ATTR_RE.finditer(snippet):
        sub, name = match.group(1), match.group(2)
        if name not in subns_map.get(sub, frozenset()):
            errors.append(f"{rel}: prose references unknown API `pgd.{sub}.{name}`")
    return errors


@lru_cache(maxsize=1)
def _orm_class_members() -> frozendict[str, frozendict[str, CallSig | None]]:
    classes = find_classes()
    return frozendict(
        {
            name: _public_class_members(classes[name])
            for name in sorted(_ORM_CLASSES)
            if name in classes
        }
    )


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
        for kw in extract_call_kwargs(snippet, end):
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
    """Verify inline-code `pgd.*`, `pgdm.*`, `pool.*(`, `tx.*(`, `.allow_*(`, and ORM methods."""
    rel = src.relative_to(REPO_ROOT).as_posix()
    prose = _FENCED_RE.sub("", text)
    surface = _public_surface()
    seen: set[str] = set()
    errors: list[str] = []
    orm_members = _orm_class_members()
    for match in _INLINE_CODE_RE.finditer(prose):
        snippet = match.group(1)
        for err in (
            *_check_snippet(rel, snippet, surface),
            *_check_orm_methods(rel, snippet),
            *check_prose_call_kwargs(rel, snippet, orm_members),
        ):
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
    """Verify `pgd.*` / `pgdm.*` mentions inside migration hazard `suggestion=` literals."""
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

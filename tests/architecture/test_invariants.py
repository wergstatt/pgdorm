import ast
import inspect
import io
import re
import tokenize
import tomllib

import pgdorm as pgd
from pgdorm import typing as pgt
from repo_lint import lint_repo_cached
from tests.architecture._common import PKG_ROOT, REPO_ROOT


def test_pgdorm_dataclasses_are_frozen_kw_only_and_slotted() -> None:
    violations = lint_repo_cached().errors_for("dataclass-options")
    assert not violations, (
        "All pgdorm/tools/bench dataclasses must set frozen=True, kw_only=True, slots=True:\n  "
        + "\n  ".join(violations)
    )


def test_pgdorm_dataclasses_use_replace_not_manual_reconstruction() -> None:
    """Forbid manual `Cls(a=self.a, b=self.b, ...)` (>=4 `self.*` kwargs) on `@dataclass`es."""
    violations = lint_repo_cached().errors_for("dataclass-replace")
    assert not violations, (
        "Use dataclasses.replace(self, ...) instead of manual multi-field reconstruction:\n  "
        + "\n  ".join(violations)
    )


def test_no_mocking_in_test_suite() -> None:
    """Enforce zero mocking in `tests/` via Ruff TID251 banned-api."""
    pyproj = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    banned = pyproj["tool"]["ruff"]["lint"]["flake8-tidy-imports"]["banned-api"]
    for mod in ("unittest.mock", "mock", "pytest_mock"):
        assert mod in banned, f"Expected `{mod}` in Ruff banned-api"


def test_zero_raw_sql_api_and_internal_discipline() -> None:
    """Enforce zero public raw SQL execution API across `pgdorm` and zero `query_raw` in code."""
    forbidden_public = frozenset(
        {"query_raw", "execute_raw", "sql", "raw", "ident", "Sql", "RawFragment", "Ident", "RunSql"}
    )
    leaked_exports = sorted(set(pgd.__all__) & forbidden_public)
    assert not leaked_exports, f"Public raw SQL exports are forbidden: {leaked_exports}"

    for cls in (
        pgd.Pool,
        pgt.ReadPool,
        pgd.Transaction,
        pgt.ReadTransaction,
    ):
        leaked_attrs = sorted(a for a in forbidden_public if hasattr(cls, a))
        assert not leaked_attrs, f"{cls.__name__} must not expose raw SQL methods: {leaked_attrs}"

    ast_hits = lint_repo_cached().errors_for("raw-sql-ast")
    assert not ast_hits, (
        "Zero raw SQL / DDL string / `_execute_ddl` discipline violated:\n  "
        + "\n  ".join(ast_hits)
    )


def test_no_untyped_getattr_in_migrate_cli() -> None:
    """Forbid dynamic `getattr(...)` on CLI options in `migrate/_cli/` (keep typed dataclasses)."""
    hits = lint_repo_cached().errors_for("cli-no-getattr")
    assert not hits, (
        "CLI options in python/pgdorm/migrate/_cli/ must use typed dataclasses (no getattr):\n  "
        + "\n  ".join(hits)
    )


def _class_transaction_calls(fname: str, cls: ast.ClassDef) -> list[str]:
    return [
        f"runtime/{fname}:{node.lineno} ({cls.name})"
        for node in ast.walk(cls)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Transaction"
    ]


def _find_readonly_transaction_instantiations() -> list[str]:
    tx_hits: list[str] = []
    for fname in (
        "_pool/_pool.py",
        "_pool/_read_pool.py",
        "_exec/_read_executor.py",
        "_exec/_write_executor.py",
        "_exec/_tx.py",
    ):
        path = PKG_ROOT / "runtime" / fname
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for cls in tree.body:
            if isinstance(cls, ast.ClassDef) and cls.name in ("ReadPool", "ReadTransaction"):
                tx_hits.extend(_class_transaction_calls(fname, cls))
    return tx_hits


def _load_class_methods(
    rel_path: str, class_name: str
) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    path = PKG_ROOT / rel_path
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    return {n.name: n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _is_duplicate_override(
    w_fn: ast.FunctionDef | ast.AsyncFunctionDef,
    r_fn: ast.FunctionDef | ast.AsyncFunctionDef,
) -> bool:
    w_body = [s for s in w_fn.body if not _is_docstring_stmt(s)]
    r_body = [s for s in r_fn.body if not _is_docstring_stmt(s)]
    same_body = ast.dump(ast.Module(body=w_body, type_ignores=[])) == ast.dump(
        ast.Module(body=r_body, type_ignores=[])
    )
    same_sig = ast.unparse(w_fn.args) == ast.unparse(r_fn.args)
    return same_body and (same_sig or len(w_body) > 1)


def _find_duplicate_write_overrides() -> list[str]:
    read_defs = _load_class_methods("runtime/_exec/_exec_api.py", "_ReadExecutor")
    write_defs = _load_class_methods("runtime/_exec/_exec_api.py", "_WriteExecutor")
    return [
        f"_WriteExecutor.{name} (line {w_fn.lineno}) duplicates _ReadExecutor.{name}"
        for name, w_fn in sorted(write_defs.items())
        if (r_fn := read_defs.get(name)) is not None and _is_duplicate_override(w_fn, r_fn)
    ]


def test_read_write_executor_boundaries() -> None:
    """Enforce read-only pool/tx isolation and prevent redundant `_WriteExecutor` method copies."""
    tx_hits = _find_readonly_transaction_instantiations()
    assert not tx_hits, (
        "ReadPool and ReadTransaction must never instantiate writable Transaction(...):\n  "
        + "\n  ".join(tx_hits)
    )
    dup_violations = _find_duplicate_write_overrides()
    assert not dup_violations, (
        "_WriteExecutor overrides of _ReadExecutor methods must only be 1-line type-widening "
        "delegations (ReadQuery -> Executable), never identical or multi-line duplicates:\n  "
        + "\n  ".join(dup_violations)
    )


def _is_docstring_stmt(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


_PROCESS_TOKEN_RE = re.compile(
    r"(?i)(?:^|_)(?:wave\d+[a-z]?|w\d+[a-z]?|p[0-4]|issue\d*|bug\d*|bugs|fixes|hotfix|pr\d+|mr\d+|sprint\d*|adversarial|pentest|redteam)(?:_|$)"
)
_PROCESS_PASCAL_RE = re.compile(r"^(?:Wave\d+[a-z]?|W\d+[a-z]?|Issue\d+|Bug\d+)[A-Z]")
_PROCESS_COMMENT_RE = re.compile(
    r"(?i)(?:\b(?:issue|bug|gh|gl)\s*#?\d+\b|\b(?:mr|pr)\s*[#!]?\d+\b|#\s*#\d+\b"
    r"|\bwave\s+\d+\s+(?:user\s+flows|cross-schema))"
)
# Legitimate domain terms whose identifiers happen to match the process-token pattern:
# - wire-pipelining `@pipe.wave` callback (`wave2`)
# - docsgen case-study GitLab link formatter (`issue_links`)
_TIMELESS_DEF_ALLOWLIST = frozenset(
    {
        ("tests/integration/runtime/pipelining/test_pipelining.py", "wave2"),
        ("tools/docsgen/cases.py", "issue_links"),
    }
)


def _scan_process_file_stems() -> list[str]:
    hits: list[str] = []
    for root_name in ("python", "tests", "tools", "bench", "examples"):
        root = REPO_ROOT / root_name
        if not root.exists():
            continue
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.suffix in (".py", ".pyi") and _PROCESS_TOKEN_RE.search(p.stem):
                hits.append(f"file stem: {p.relative_to(REPO_ROOT)}")
    return hits


def _scan_file_process_defs(rel: str, tree: ast.Module) -> list[str]:
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if (rel, node.name) in _TIMELESS_DEF_ALLOWLIST:
            continue
        if _PROCESS_TOKEN_RE.search(node.name) or _PROCESS_PASCAL_RE.search(node.name):
            hits.append(f"symbol: {rel}:{node.lineno} {node.name}")
    return hits


def _scan_process_defs() -> list[str]:
    hits: list[str] = []
    for root_name in ("python", "tests", "tools", "bench"):
        root = REPO_ROOT / root_name
        if not root.exists():
            continue
        for p in sorted(root.rglob("*.py")):
            rel = p.relative_to(REPO_ROOT).as_posix()
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            hits.extend(_scan_file_process_defs(rel, tree))
    return hits


def _scan_file_docstrings(rel: str, tree: ast.Module) -> list[str]:
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        doc = ast.get_docstring(node, clean=False)
        if doc and (m := _PROCESS_COMMENT_RE.search(doc)):
            lineno = getattr(node, "lineno", 1)
            hits.append(f"docstring: {rel}:{lineno} ({m.group(0)!r})")
    return hits


def _scan_file_comments(rel: str, src: str) -> list[str]:
    return [
        f"comment: {rel}:{tok.start[0]} ({m.group(0)!r})"
        for tok in tokenize.generate_tokens(io.StringIO(src).readline)
        if tok.type == tokenize.COMMENT and (m := _PROCESS_COMMENT_RE.search(tok.string))
    ]


def _scan_process_comments_and_docstrings() -> list[str]:
    hits: list[str] = []
    for root_name in ("python", "tests"):
        root = REPO_ROOT / root_name
        for p in sorted(root.rglob("*.py")):
            rel = p.relative_to(REPO_ROOT).as_posix()
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(p))
            hits.extend(_scan_file_docstrings(rel, tree))
            hits.extend(_scan_file_comments(rel, src))
    return hits


def test_timeless_domain_naming_no_process_artifacts() -> None:
    """Forbid wave/sprint/priority/ticket/bug-grab-bag names and tracker refs in code and tests."""
    violations = [
        *_scan_process_file_stems(),
        *_scan_process_defs(),
        *_scan_process_comments_and_docstrings(),
    ]
    assert not violations, (
        "Modules, symbols, docstrings, and comments must express timeless domain concepts "
        "(no wave/priority/ticket/bug-bag artifacts):\n  " + "\n  ".join(violations)
    )


def test_no_redundant_asyncio_mark() -> None:
    """Forbid redundant `pytest.mark.asyncio` in `tests/` (`asyncio_mode = 'auto'` is global)."""
    hits = lint_repo_cached().errors_for("redundant-asyncio-mark")
    assert not hits, (
        "Remove redundant `pytest.mark.asyncio` (global `asyncio_mode = 'auto'` is enabled):\n  "
        + "\n  ".join(hits)
    )


def test_no_non_narrowing_runtime_asserts_in_pgdorm() -> None:
    """Forbid non-narrowing `assert` statements in `python/pgdorm/` (stripped by `python -O`)."""
    hits = lint_repo_cached().errors_for("non-narrowing-assert")
    assert not hits, (
        "Non-narrowing `assert` statements are forbidden in python/pgdorm/ "
        "(use explicit `if ...: raise ...` so `python -O` cannot strip checks):\n  "
        + "\n  ".join(hits)
    )


def test_no_public_sql_json_operators_or_builders() -> None:
    """Enforce that no public API reads or builds part of a JSON document in SQL."""
    root_json = sorted(name for name in pgd.__all__ if "json" in name.lower())
    assert root_json == ["jsonb"], (
        f"Only pgd.jsonb (whole-document storage) may mention json in pgdorm.__all__: {root_json}"
    )
    assert "table_row" not in pgd.__all__
    assert "index" not in inspect.signature(pgd.jsonb).parameters

    fn_json = sorted(name for name in pgd.fn.__all__ if "json" in name.lower())
    assert not fn_json, f"pgdorm.fn must not export JSON SQL builders: {fn_json}"

    types_json = sorted(name for name in pgd.types.__all__ if "json" in name.lower())
    assert not types_json, f"pgdorm.types must not export JSON SQL types: {types_json}"

    expr_json = sorted(
        name for name in dir(pgd.Expr) if not name.startswith("_") and "json" in name.lower()
    )
    assert not expr_json, f"pgd.Expr must not expose SQL JSON operators: {expr_json}"


def _is_tx_control_wire_call(node: ast.Call) -> bool:
    if not (isinstance(node.func, ast.Name) and node.func.id == "WireStmt"):
        return False
    sql_arg = next((kw.value for kw in node.keywords if kw.arg == "sql"), None)
    if sql_arg is None and node.args:
        sql_arg = node.args[0]
    if isinstance(sql_arg, ast.Call) and isinstance(sql_arg.func, ast.Name):
        return sql_arg.func.id == "build_begin_sql"
    if isinstance(sql_arg, ast.Constant) and isinstance(sql_arg.value, str):
        upper = sql_arg.value.strip().upper()
        return upper.startswith("BEGIN") or upper in ("COMMIT", "ROLLBACK")
    return False


def test_tx_envelope_single_source_and_no_sql_text_inspection() -> None:
    """Enforce single-module BEGIN/COMMIT/ROLLBACK construction and zero SQL-text inspection."""
    runtime_root = PKG_ROOT / "runtime"
    tx_stmt_hits: list[str] = []
    sql_sniff_hits: list[str] = []
    allowed_tx_file = runtime_root / "_exec" / "_compile_wire.py"

    for path in sorted(runtime_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(PKG_ROOT)
        for node in ast.walk(tree):
            if (
                path != allowed_tx_file
                and isinstance(node, ast.Call)
                and _is_tx_control_wire_call(node)
            ):
                tx_stmt_hits.append(f"{rel}:{node.lineno}")
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "row_to_json(_pgdorm_j)" in node.value
            ):
                sql_sniff_hits.append(f"{rel}:{node.lineno}")

    assert not tx_stmt_hits, (
        "BEGIN/COMMIT/ROLLBACK WireStmt instances may only be constructed in "
        "runtime/_exec/_compile_wire.py:\n  " + "\n  ".join(tx_stmt_hits)
    )
    assert not sql_sniff_hits, (
        "Runtime code must inspect CompiledQuery.is_server_json instead of SQL text:\n  "
        + "\n  ".join(sql_sniff_hits)
    )


def test_sql_cov_dispatch_happens_in_one_place() -> None:
    """Enforce that `is_sql_cov_active()` is called only inside `runtime/_exec/_runner.py`."""
    call_sites: list[str] = []
    for path in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(PKG_ROOT)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "is_sql_cov_active"
            ):
                call_sites.append(f"{rel}:{node.lineno}")
    assert len(call_sites) == 1, (
        f"is_sql_cov_active() must be called in exactly one place, got: {call_sites}"
    )
    assert call_sites[0].startswith("runtime/_exec/_runner.py:"), (
        f"is_sql_cov_active() must live in runtime/_exec/_runner.py, got: {call_sites[0]}"
    )


def test_all_public_pgdorm_errors_are_exported() -> None:
    """Every public `PgdormError` subclass in `pgdorm` must be exported in `pgdorm.errors`."""
    import pgdorm.errors as pg_errors
    import pgdorm.migrate as _pg_mig  # noqa: F401
    import pgdorm.model as _pg_model  # noqa: F401
    import pgdorm.query as _pg_query  # noqa: F401
    import pgdorm.runtime as _pg_rt  # noqa: F401

    def _walk(cls: type[BaseException]) -> set[type[BaseException]]:
        found: set[type[BaseException]] = set()
        for sub in cls.__subclasses__():
            if sub.__module__.startswith("pgdorm"):
                found.add(sub)
            found.update(_walk(sub))
        return found

    public_subs = {cls for cls in _walk(pg_errors.PgdormError) if not cls.__name__.startswith("_")}
    exported = set(pg_errors.__all__)
    missing = sorted(cls.__name__ for cls in public_subs if cls.__name__ not in exported)
    assert not missing, f"Public PgdormError subclasses missing from pgdorm.errors: {missing}"
    assert issubclass(pg_errors.AdminShutdownError, pg_errors.ConnectionLostError)
    assert issubclass(pg_errors.WireTransportError, pg_errors.ConnectionLostError)
    assert issubclass(pg_errors.OutcomeUnknownError, pg_errors.ConnectionLostError)
    assert issubclass(pg_errors.PoolTimeoutError, (pg_errors.PgdormError, TimeoutError))

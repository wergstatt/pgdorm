"""Architecture invariant: `except BaseException` in runtime/ and migrate/ must always raise."""

import ast
from collections.abc import Sequence

import pytest

from tests.architecture._common import PKG_ROOT

pytestmark = pytest.mark.architecture

_NEVER_RERAISE_HELPERS = frozenset({"reraise_wire_error", "reraise_commit_error"})


def _is_base_exception_handler(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    if isinstance(handler.type, ast.Name):
        return handler.type.id == "BaseException"
    if isinstance(handler.type, ast.Tuple):
        return any(
            isinstance(elt, ast.Name) and elt.id == "BaseException" for elt in handler.type.elts
        )
    return False


def _stmt_always_raises(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Raise):
        return True
    if (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Call)
        and isinstance(stmt.value.func, ast.Name)
        and stmt.value.func.id in _NEVER_RERAISE_HELPERS
    ):
        return True
    if isinstance(stmt, ast.If):
        return (
            bool(stmt.orelse)
            and _block_always_raises(stmt.body)
            and _block_always_raises(stmt.orelse)
        )
    if isinstance(stmt, (ast.Try, ast.TryStar)):
        if _block_always_raises(stmt.finalbody):
            return True
        body_ok = _block_always_raises(stmt.body) or _block_always_raises(stmt.orelse)
        return body_ok and all(_block_always_raises(h.body) for h in stmt.handlers)
    return False


def _block_always_raises(stmts: Sequence[ast.stmt]) -> bool:
    return any(_stmt_always_raises(s) for s in stmts)


def test_no_swallowing_base_exception_handlers_in_runtime_and_migrate() -> None:
    """Forbid `except BaseException` in runtime/ and migrate/ that can exit without raising."""
    violations: list[str] = []
    for subpkg in ("runtime", "migrate"):
        root = PKG_ROOT / subpkg
        for path in sorted(root.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            rel = path.relative_to(PKG_ROOT).as_posix()
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.ExceptHandler)
                    and _is_base_exception_handler(node)
                    and not _block_always_raises(node.body)
                ):
                    violations.append(f"{rel}:{node.lineno}")
    assert not violations, (
        "`except BaseException` handlers in runtime/ and migrate/ must unconditionally raise "
        "(catch `Exception` when swallowing non-fatal cleanup errors):\n  "
        + "\n  ".join(violations)
    )

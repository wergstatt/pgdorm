import contextlib
import difflib
import importlib.util
import io
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from pgdorm.testing import TestDB, normalize_sql_for_docs

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"

_EXAMPLE_FILE_RE = re.compile(r"^(\d{3})_([a-z][a-z0-9_]*)\.py$")
_EXPECT_LINE_RE = re.compile(r"^(\s*)# => (.*)$")
_EXPECT_EMPTY_RE = re.compile(r"^(\s*)# =>\s*$")
_UUIDV7_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)


def _discover_example_paths() -> list[Path]:
    return sorted(
        p for p in EXAMPLES_DIR.glob("*.py") if _EXAMPLE_FILE_RE.match(p.name) is not None
    )


def _load_module(path: Path, module_name: str) -> Any:
    if str(EXAMPLES_DIR) not in sys.path:
        sys.path.insert(0, str(EXAMPLES_DIR))
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not create module spec for {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _normalize_output(raw_stdout: str) -> list[str]:
    cleaned = normalize_sql_for_docs(raw_stdout)
    cleaned = _UUIDV7_RE.sub("<UUIDv7>", cleaned)
    return cleaned.splitlines()


def _parse_expected_lines(path: Path) -> list[str]:
    expected: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if match := _EXPECT_LINE_RE.match(line):
            expected.append(match.group(2))
        elif _EXPECT_EMPTY_RE.match(line):
            expected.append("")
    return expected


def _rewrite_expected_lines(path: Path, actual: list[str]) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    expect_indices = [
        idx
        for idx, line in enumerate(lines)
        if _EXPECT_LINE_RE.match(line) or _EXPECT_EMPTY_RE.match(line)
    ]
    if len(expect_indices) != len(actual):
        raise AssertionError(
            f"{path.name}: --update-examples found {len(expect_indices)} `# =>` line(s) "
            f"but script printed {len(actual)} line(s); adjust `# =>` slots manually."
        )
    for idx, new_val in zip(expect_indices, actual, strict=True):
        indent = lines[idx][: len(lines[idx]) - len(lines[idx].lstrip())]
        lines[idx] = f"{indent}# => {new_val}" if new_val else f"{indent}# =>"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    "example_path",
    _discover_example_paths(),
    ids=lambda p: p.name,
)
async def test_example_sqllogictest(
    example_path: Path,
    pg_db: TestDB,
    request: pytest.FixtureRequest,
) -> None:
    mod = _load_module(example_path, f"_pgdorm_example_{example_path.stem}")
    run_fn = getattr(mod, "run", None)
    assert callable(run_fn), f"{example_path.name} must define `async def run(pool: pg.Pool)`"

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        await run_fn(pg_db)

    actual = _normalize_output(buf.getvalue())
    expected = _parse_expected_lines(example_path)
    assert expected, f"{example_path.name} must declare at least one inline `# => ...` expectation"

    if bool(request.config.getoption("--update-examples")):
        _rewrite_expected_lines(example_path, actual)
        return

    if actual != expected:
        diff = "\n".join(
            difflib.unified_diff(
                expected,
                actual,
                fromfile=f"{example_path.name} (# => expected)",
                tofile=f"{example_path.name} (live PG output)",
                lineterm="",
            )
        )
        raise AssertionError(
            f"Example output drift in {example_path.name} "
            f"(run `uv run --no-sync pytest tests/test_examples.py --update-examples`):\n{diff}"
        )


def test_examples_loc_prefixes_imports_and_docs_directives() -> None:
    tools = _load_module(EXAMPLES_DIR / "_tools.py", "_pgdorm_examples_tools")
    errors: list[str] = tools.check_all()
    assert not errors, "Examples hygiene check failed:\n  " + "\n  ".join(errors)

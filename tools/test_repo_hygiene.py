from pathlib import Path

import pytest

from archmap.metrics import load_budget
from repo_hygiene import (
    GRANDFATHERED_SOURCE_FILE_LINES,
    MAX_CODE_FILE_BYTES,
    MAX_CODE_FILE_LINES,
    MAX_FILE_BYTES,
    MAX_SOURCE_FILE_LINES,
    MAX_SVG_BYTES,
    REPO_ROOT,
    check_files,
    is_allowed_path,
)
from repo_lint import lint_file, lint_file_issues, lint_repo_report


def test_allowlist_accepts_known_and_rejects_binaries() -> None:
    assert is_allowed_path(Path("python/pgdorm/py.typed"))
    assert is_allowed_path(Path("LICENSE"))
    assert is_allowed_path(Path(".gitlab/allowed_signers"))
    assert is_allowed_path(Path("docs/assets/schema_full.svg"))
    assert is_allowed_path(Path("docs/assets/fonts/Fraunces-Variable.woff2"))
    assert is_allowed_path(Path("docs/assets/art/brand/social-card.png"))
    assert is_allowed_path(Path(".coveragerc.unit"))
    assert is_allowed_path(Path("tests/quickstart/__snapshots__/test_a.ambr"))
    assert is_allowed_path(Path("crates/pgdorm-compiler/tests/snapshots/select_golden__a.snap"))

    assert not is_allowed_path(Path("scripts/deploy.sh"))
    assert not is_allowed_path(Path("tools/helper.cjs"))
    assert not is_allowed_path(Path("random/font.woff2"))
    assert not is_allowed_path(Path("dist/pgdorm-0.1.0.whl"))
    assert not is_allowed_path(Path("python/pgdorm/_pgdorm.abi3.so"))
    assert not is_allowed_path(Path("python/pgdorm/_pgdorm.abi3t.so"))
    assert not is_allowed_path(Path(".DS_Store"))
    assert not is_allowed_path(Path("data/sample.parquet"))
    assert not is_allowed_path(Path("docs/screenshot.png"))


def test_size_caps_and_nul_byte_detection(tmp_path: Path) -> None:
    ok_py = tmp_path / "ok.py"
    ok_py.write_text("x = 1\n", encoding="utf-8")
    assert check_files([Path("ok.py")], root=tmp_path) == []

    big_md = tmp_path / "huge.md"
    big_md.write_bytes(b"a" * (MAX_FILE_BYTES + 1))
    errs = check_files([Path("huge.md")], root=tmp_path)
    assert any("single-file cap" in e for e in errs)

    bin_py = tmp_path / "fake.py"
    bin_py.write_bytes(b"\x00\x01binary")
    errs_bin = check_files([Path("fake.py")], root=tmp_path)
    assert any("NUL bytes" in e for e in errs_bin)


def test_code_file_line_and_byte_ceilings(tmp_path: Path) -> None:
    def _write(rel: str, data: bytes) -> Path:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return Path(rel)

    at_line_limit = _write("tools/exact_lines.py", b"x = 1\n" * MAX_CODE_FILE_LINES)
    assert check_files([at_line_limit], root=tmp_path) == []

    over_lines = _write("tools/too_many_lines.py", b"x = 1\n" * (MAX_CODE_FILE_LINES + 1))
    errs_lines = check_files([over_lines], root=tmp_path)
    assert any(f"{MAX_CODE_FILE_LINES}-line code file ceiling" in e for e in errs_lines)

    at_byte_limit = _write("crates/demo/src/exact.rs", b"/" * MAX_CODE_FILE_BYTES)
    assert check_files([at_byte_limit], root=tmp_path) == []

    over_bytes = _write("crates/demo/src/wide.rs", b"/" * (MAX_CODE_FILE_BYTES + 1))
    errs_bytes = check_files([over_bytes], root=tmp_path)
    assert any(f"{MAX_CODE_FILE_BYTES:,}-byte code file ceiling" in e for e in errs_bytes)

    both = _write("tools/huge_both.py", (b"x" * 100 + b"\n") * (MAX_CODE_FILE_LINES + 1))
    errs_both = check_files([both], root=tmp_path)
    assert any("line code file ceiling" in e for e in errs_both)
    assert any("byte code file ceiling" in e for e in errs_both)

    # Exempt paths and non-code files are unaffected.
    pyi_stub = _write(
        "python/pgdorm/_pgdorm.pyi", (b"x" * 100 + b"\n") * (MAX_CODE_FILE_LINES + 10)
    )
    example_py = _write("examples/long_story.py", (b"x" * 100 + b"\n") * (MAX_CODE_FILE_LINES + 10))
    long_md = _write("docs/long.md", b"text\n" * (MAX_CODE_FILE_LINES + 10))
    assert check_files([pyi_stub, example_py, long_md], root=tmp_path) == []

    # Proactive <= 450 LOC ceiling applies to python/ and crates/ source files.
    src_at_limit = _write("python/pgdorm/demo.py", b"x = 1\n" * MAX_SOURCE_FILE_LINES)
    assert check_files([src_at_limit], root=tmp_path) == []

    src_over_limit = _write("python/pgdorm/too_big.py", b"x = 1\n" * (MAX_SOURCE_FILE_LINES + 1))
    errs_src = check_files([src_over_limit], root=tmp_path)
    assert any(f"{MAX_SOURCE_FILE_LINES}-line source file ceiling" in e for e in errs_src)

    rs_over_limit = _write("crates/demo/src/too_big.rs", b"// ok\n" * (MAX_SOURCE_FILE_LINES + 1))
    errs_rs = check_files([rs_over_limit], root=tmp_path)
    assert any(f"{MAX_SOURCE_FILE_LINES}-line source file ceiling" in e for e in errs_rs)

    # Non-source paths (tools/, tests/) remain governed by the 800-line ceiling.
    tool_mid = _write("tools/mid_size.py", b"x = 1\n" * (MAX_SOURCE_FILE_LINES + 50))
    assert check_files([tool_mid], root=tmp_path) == []

    # Grandfathered source files pass up to their pinned cap and fail if grown by even 1 line.
    sample_gf, gf_cap = next(iter(GRANDFATHERED_SOURCE_FILE_LINES.items()))
    gf_at_cap = _write(sample_gf, b"// ok\n" * gf_cap)
    assert check_files([gf_at_cap], root=tmp_path) == []

    gf_grown = _write(sample_gf, b"// ok\n" * (gf_cap + 1))
    errs_gf = check_files([gf_grown], root=tmp_path)
    assert any("grandfathered source file grew" in e for e in errs_gf)


def test_grandfathered_source_caps_match_live_repo() -> None:
    for rel, cap in GRANDFATHERED_SOURCE_FILE_LINES.items():
        path = REPO_ROOT / rel
        assert path.is_file(), f"Stale grandfathered entry (missing file): {rel}"
        live_lines = len(path.read_bytes().splitlines())
        assert cap > MAX_SOURCE_FILE_LINES, f"Unnecessary grandfather cap <= 450: {rel}"
        assert live_lines <= cap, f"Live file {rel} ({live_lines}) exceeds cap ({cap})"


def test_svg_hygiene_checks(tmp_path: Path) -> None:
    good = tmp_path / "good.svg"
    good.write_text('<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>')
    assert check_files([Path("good.svg")], root=tmp_path) == []

    raster = tmp_path / "raster.svg"
    raster.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><image href="data:image/png;base64,AA=="/></svg>'
    )
    assert any("raster" in e for e in check_files([Path("raster.svg")], root=tmp_path))

    script = tmp_path / "xss.svg"
    script.write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
    assert any("<script>" in e for e in check_files([Path("xss.svg")], root=tmp_path))

    bad_xml = tmp_path / "broken.svg"
    bad_xml.write_text("<svg><unclosed></svg>")
    assert any("malformed SVG XML" in e for e in check_files([Path("broken.svg")], root=tmp_path))

    huge_svg = tmp_path / "huge.svg"
    huge_svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><!-- ' + ("x" * MAX_SVG_BYTES) + " --></svg>"
    )
    assert any("SVG exceeds" in e for e in check_files([Path("huge.svg")], root=tmp_path))

    diag_dir = tmp_path / "docs" / "assets" / "art" / "diagrams"
    diag_dir.mkdir(parents=True)
    light_only = diag_dir / "sample.svg"
    light_only.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>'
    )
    assert any(
        "prefers-color-scheme: dark" in e
        for e in check_files([Path("docs/assets/art/diagrams/sample.svg")], root=tmp_path)
    )
    themed = diag_dir / "themed.svg"
    themed.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg">'
        "<style>@media (prefers-color-scheme: dark){:root{--dorm-d-bg:#121726}}</style>"
        '<rect width="10" height="10"/></svg>'
    )
    assert check_files([Path("docs/assets/art/diagrams/themed.svg")], root=tmp_path) == []


def test_str_subscript_rule_rejects_internal_dict_bags(tmp_path: Path) -> None:
    bad = tmp_path / "python" / "pgdorm" / "query" / "_sample.py"
    bad.parent.mkdir(parents=True)
    bad.write_text('def f(d: dict[str, int]) -> int:\n    return d["foo"]\n', encoding="utf-8")
    errs = lint_file(bad, root=tmp_path)
    assert any("string-literal dict subscript" in e for e in errs)

    lit_ok = tmp_path / "python" / "pgdorm" / "query" / "_lit_ok.py"
    lit_ok.write_text('from typing import Literal\ntype Mode = Literal["fast"]\n', encoding="utf-8")
    assert lint_file(lit_ok, root=tmp_path) == []

    boundary_ok = tmp_path / "python" / "pgdorm" / "runtime" / "_trace.py"
    boundary_ok.parent.mkdir(parents=True)
    boundary_ok.write_text(
        'def g(d: dict[str, str]) -> str:\n    return d["Plan"]\n', encoding="utf-8"
    )
    assert lint_file(boundary_ok, root=tmp_path) == []


def test_indented_multiline_sql_rule_in_tests(tmp_path: Path) -> None:
    test_dir = tmp_path / "tests" / "integration" / "migrations"
    test_dir.mkdir(parents=True)

    bad = test_dir / "test_bad_sql.py"
    bad.write_text(
        "def f() -> str:\n"
        '    return """\n'
        "        CREATE TABLE demo (\n"
        "            demo_id BIGINT PRIMARY KEY\n"
        "        );\n"
        '        """\n',
        encoding="utf-8",
    )
    errs = lint_file(bad, root=tmp_path)
    assert len(errs) == 1
    assert "clean_sql" in errs[0]

    bad_fstr = test_dir / "test_bad_fstr.py"
    bad_fstr.write_text(
        "def f(name: str) -> str:\n"
        '    return f"""\n'
        "        ALTER TABLE {name}\n"
        "        ADD COLUMN extra TEXT;\n"
        '        """\n',
        encoding="utf-8",
    )
    fstr_errs = lint_file(bad_fstr, root=tmp_path)
    assert len(fstr_errs) == 1
    assert "clean_sql" in fstr_errs[0]

    ok = test_dir / "test_ok_sql.py"
    ok.write_text(
        "import textwrap\n"
        "from textwrap import dedent\n"
        "from tests.test_support.sql import clean_sql\n\n"
        'MODULE_SQL = """\n'
        "CREATE TABLE demo (\n"
        "    demo_id BIGINT PRIMARY KEY\n"
        ");\n"
        '"""\n\n'
        "def f(name: str) -> tuple[str, str, str, str]:\n"
        '    """CREATE TABLE in a docstring is ignored.\n\n    Line 2.\n    """\n'
        '    a = clean_sql("""\n'
        "        CREATE TABLE demo (\n"
        "            demo_id BIGINT PRIMARY KEY\n"
        "        );\n"
        '        """)\n'
        '    b = dedent("""\n'
        "        CREATE VIEW v AS\n"
        "        SELECT 1;\n"
        '        """).strip()\n'
        '    c = textwrap.dedent(f"""\n'
        "        ALTER TABLE {name}\n"
        "        ADD COLUMN extra TEXT;\n"
        '        """)\n'
        '    d = "CREATE TABLE one_line (id INT PRIMARY KEY);"\n'
        "    return a, b, c, d\n",
        encoding="utf-8",
    )
    assert lint_file(ok, root=tmp_path) == []


def test_repo_lint_consolidated_rules(tmp_path: Path) -> None:
    def _write(rel: str, src: str) -> Path:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(src, encoding="utf-8")
        return path

    # 1. `no-mocking` catches `unittest.mock.*` submodule imports.
    mock_file = _write("tests/test_m.py", "from unittest.mock.patch import object\n")
    issues, _ = lint_file_issues(mock_file, root=tmp_path)
    assert {i.rule for i in issues} == {"no-mocking"}

    # 2. `type-ignore` scans comments via tokenize and ignores string literals.
    ti_ok = _write("python/pgdorm/ok_str.py", 'MSG = "never use # type: ignore here"\n')
    assert lint_file(ti_ok, root=tmp_path) == []
    ti_bad = _write("tools/bad_ti.py", "x = 1  # type: ignore[assignment]\n")
    issues, _ = lint_file_issues(ti_bad, root=tmp_path)
    assert {i.rule for i in issues} == {"type-ignore"}

    # 3. `dataclass-options` and `dataclass-replace`.
    dc_bad = _write(
        "python/pgdorm/bad_dc.py",
        "from dataclasses import dataclass\n\n"
        "@dataclass\n"
        "class Box:\n"
        "    a: int\n    b: int\n    c: int\n    d: int\n"
        "    def clone(self) -> 'Box':\n"
        "        return Box(a=self.a, b=self.b, c=self.c, d=self.d)\n",
    )
    issues, _ = lint_file_issues(dc_bad, root=tmp_path)
    assert {"dataclass-options", "dataclass-replace"} <= {i.rule for i in issues}

    # 4. `ffi-arity`, `cli-no-getattr`, `raw-sql-ast`, `no-internal-typed-dict`.
    ffi_bad = _write(
        "python/pgdorm/bad_ffi.py",
        "from pgdorm._pgdorm import compile_query\ncompile_query(1, 2, 3, 4, 5, 6, 7, 8, 9)\n",
    )
    assert {i.rule for i in lint_file_issues(ffi_bad, root=tmp_path)[0]} == {"ffi-arity"}

    cli_bad = _write(
        "python/pgdorm/migrate/_cli/_x.py",
        "def f(o: object) -> object:\n    return getattr(o, 'x')\n",
    )
    assert {i.rule for i in lint_file_issues(cli_bad, root=tmp_path)[0]} == {"cli-no-getattr"}

    raw_bad = _write(
        "python/pgdorm/runtime/_raw.py",
        "def f(p: object) -> str:\n    p.query_raw('x')\n    return 'CREATE TABLE foo (id INT)'\n",
    )
    raw_issues, _ = lint_file_issues(raw_bad, root=tmp_path)
    assert len(raw_issues) == 2
    assert {i.rule for i in raw_issues} == {"raw-sql-ast"}

    td_bad = _write(
        "python/pgdorm/bad_td.py",
        "from typing import TypedDict\nclass Bad(TypedDict):\n    x: int\n",
    )
    assert {i.rule for i in lint_file_issues(td_bad, root=tmp_path)[0]} == {
        "no-internal-typed-dict"
    }

    # 5. `redundant-asyncio-mark` and `typing-boundary` + `typing-casts-cap`.
    async_bad = _write(
        "tests/test_async.py",
        "import pytest\n@pytest.mark.asyncio\nasync def test_x() -> None:\n    pass\n",
    )
    assert {i.rule for i in lint_file_issues(async_bad, root=tmp_path)[0]} == {
        "redundant-asyncio-mark"
    }

    tb_bad = _write(
        "python/pgdorm/bad_tb.py",
        "from typing import Any, cast\ndef f(x: Any) -> int:\n    return cast(int, x)\n",
    )
    tb_issues, cast_count = lint_file_issues(tb_bad, root=tmp_path)
    assert cast_count == 1
    assert {i.rule for i in tb_issues} == {"typing-boundary-any", "typing-boundary-cast"}

    # Repo report respects `[limits].typing_casts` from budget.toml.
    _write(
        "tools/archmap/budget.toml",
        "[limits]\nfunction_args = 8\nfunction_cognitive = 15\n"
        "ffi_call_arity = 8\ntyping_casts = 0\n",
    )
    report = lint_repo_report(root=tmp_path, dirs=("python",))
    assert report.typing_cast_count == 1
    assert report.errors_for("typing-casts-cap")


def test_non_narrowing_assert_rule_in_pkg(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "python" / "pgdorm" / "runtime"
    pkg_dir.mkdir(parents=True)

    ok_file = pkg_dir / "_ok_narrow.py"
    ok_file.write_text(
        "def f(x: object, cls: type[object]) -> None:\n"
        "    assert x is not None\n"
        "    assert x is None or isinstance(x, int)\n"
        "    assert isinstance(x, (int, str)) and issubclass(cls, object)\n",
        encoding="utf-8",
    )
    assert lint_file(ok_file, root=tmp_path) == []

    bad_file = pkg_dir / "_bad_asserts.py"
    bad_file.write_text(
        "def g(x: int, flag: bool, rows: list[int]) -> None:\n"
        "    assert rows == []\n"
        "    assert x != 0\n"
        "    assert flag is True\n"
        "    assert flag is False\n"
        "    assert flag\n",
        encoding="utf-8",
    )
    issues, _ = lint_file_issues(bad_file, root=tmp_path)
    assert len(issues) == 5
    assert {i.rule for i in issues} == {"non-narrowing-assert"}

    # Tests outside python/pgdorm/ remain free to use pytest value assertions.
    test_file = tmp_path / "tests" / "unit" / "test_ok.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_v() -> None:\n    assert 1 == 1\n", encoding="utf-8")
    assert lint_file(test_file, root=tmp_path) == []


def test_load_budget_rejects_cognitive_complexity_grandfathering(tmp_path: Path) -> None:
    bad_budget = tmp_path / "budget.toml"
    bad_budget.write_text(
        "[limits]\n"
        "function_args = 8\n"
        "function_cognitive = 15\n"
        "docs_branch_cov = 70.0\n"
        "rust_diff_cov = 90.0\n"
        "sql_branch_cov = 99.0\n\n"
        "[functions]\n"
        '"tools/demo.py::heavy" = 20\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Cognitive-complexity grandfathering"):
        load_budget(bad_budget)

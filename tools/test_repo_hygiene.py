from pathlib import Path

from repo_hygiene import MAX_FILE_BYTES, MAX_SVG_BYTES, check_files, is_allowed_path
from repo_lint import lint_file


def test_allowlist_accepts_known_and_rejects_binaries() -> None:
    assert is_allowed_path(Path("python/pgdorm/py.typed"))
    assert is_allowed_path(Path("LICENSE"))
    assert is_allowed_path(Path(".gitlab/allowed_signers"))
    assert is_allowed_path(Path("docs/assets/schema_full.svg"))
    assert is_allowed_path(Path("docs/assets/fonts/Geist-Variable.woff2"))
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

"""Tests for the ``<!-- dorm:schema-diff ... -->`` renderer."""

import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from docsgen.regions import Region  # noqa: E402
from docsgen.render import Ctx  # noqa: E402
from docsgen.schema_diff import extract_class_source, render_schema_diff  # noqa: E402


def test_extract_nested_class_dedents_cleanly(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "class AfterAdd:\n"
        "    class Dormitory(pg.Table):\n"
        "        code: pg.Col[str]\n"
        "        quiet_hours: pg.Col[bool] = pg.col(default=True)\n",
        encoding="utf-8",
    )
    got = extract_class_source(sample, "AfterAdd.Dormitory")
    assert got.startswith("class Dormitory(pg.Table):\n")
    assert "    quiet_hours: pg.Col[bool] = pg.col(default=True)" in got


def test_extract_missing_class_raises(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text("class Other:\n    pass\n", encoding="utf-8")
    with pytest.raises(KeyError, match="Missing"):
        extract_class_source(sample, "Other.Missing")


def test_render_schema_diff_single_target() -> None:
    region = Region(
        kind="schema-diff",
        arg="mig_blueprints_and_sync#AfterAdd.Dormitory",
        body="",
        start=0,
        end=0,
    )
    rendered = render_schema_diff(Ctx(src=Path("docs/migrations/01.md"), page=None), region)
    assert rendered.startswith('```diff title="models.py · Dormitory"\n')
    assert " class Dormitory(pg.Table):" in rendered
    assert "+    quiet_hours: Col[bool] = pg.col(default=True)" in rendered
    assert "class AfterAdd:" not in rendered


def test_render_schema_diff_rejects_bad_arity_or_identical() -> None:
    ctx = Ctx(src=Path("docs/migrations/01.md"), page=None)
    with pytest.raises(ValueError, match="1 or 2 targets"):
        render_schema_diff(ctx, Region(kind="schema-diff", arg="", body="", start=0, end=0))
    with pytest.raises(ValueError, match="identical"):
        render_schema_diff(
            ctx,
            Region(
                kind="schema-diff",
                arg="schema#Dormitory schema#Dormitory",
                body="",
                start=0,
                end=0,
            ),
        )

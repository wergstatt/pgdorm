from pathlib import Path

import pytest

from docsgen.timeless import timeless_errors


@pytest.mark.parametrize(
    "text",
    [
        "Runs on PostgreSQL 18+ only.",
        "A PG 19 feature.",
        "Needs Python 3.15 syntax.",
        "Checked with `mypy --strict`.",
        "Rejected by `ty` at check time.",
        "Build it with maturin first.",
    ],
)
def test_flags_pins_and_tool_names(tmp_path: Path, text: str) -> None:
    src = tmp_path / "story" / "page.md"
    assert timeless_errors(src, text, docs_dir=tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "Runs on PostgreSQL, the database.",
        "```bash\nuv run maturin develop  # PostgreSQL 18\n```\n",
        "Reads the `type` of each column.",
    ],
)
def test_allows_timeless_prose_and_code(tmp_path: Path, text: str) -> None:
    src = tmp_path / "story" / "page.md"
    assert timeless_errors(src, text, docs_dir=tmp_path) == []


@pytest.mark.parametrize("rel", ["guide/first-shift.md", "adr/0001.md", "benchmarks/index.md"])
def test_exempt_pages(tmp_path: Path, rel: str) -> None:
    assert timeless_errors(tmp_path / rel, "PostgreSQL 18 and `mypy`", docs_dir=tmp_path) == []

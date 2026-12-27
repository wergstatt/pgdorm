"""Unit tests for `tools/agents_status.py`."""

import json
from pathlib import Path

from agents_status import (
    format_proposal_body,
    list_agents_files,
    parse_glab_issues,
    read_codegraph_stats,
)


def test_list_agents_files_skips_ignored_dirs(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("a\nb\n", encoding="utf-8")
    (tmp_path / "python" / "pgdorm").mkdir(parents=True)
    (tmp_path / "python" / "pgdorm" / "AGENTS.md").write_text("c\n", encoding="utf-8")
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "AGENTS.md").write_text("ignored\n", encoding="utf-8")

    assert list_agents_files(tmp_path) == [("AGENTS.md", 2), ("python/pgdorm/AGENTS.md", 1)]


def test_read_codegraph_stats(tmp_path: Path) -> None:
    assert read_codegraph_stats(tmp_path, dsn="") is None
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(
        "def helper() -> int:\n    return 1\n\ndef entry() -> int:\n    return helper()\n",
        encoding="utf-8",
    )
    stats = read_codegraph_stats(tmp_path, dsn="")
    assert stats is not None
    files_n, nodes_n, edges_n = stats
    assert files_n == 1
    assert nodes_n >= 3
    assert edges_n >= 3


def test_parse_glab_issues_and_format_body() -> None:
    payload = json.dumps(
        [
            {
                "iid": 230,
                "title": "AGENTS.md (python/pgdorm/AGENTS.md): mention ruff format",
                "web_url": "https://gitlab.com/wergstatt/pgdorm/-/issues/230",
                "created_at": "2026-12-19T22:10:00Z",
            }
        ]
    )
    parsed = parse_glab_issues(payload)
    assert len(parsed) == 1
    assert parsed[0].iid == 230
    assert parsed[0].created_at == "2026-12-19"

    body = format_proposal_body(
        target="python/pgdorm/AGENTS.md",
        friction="Hit complexipy limit in _compile.py",
        proposal="Split helper before merging",
    )
    assert "`python/pgdorm/AGENTS.md`" in body
    assert "/grill-me" in body

"""Unit tests for `tools/agents_status.py`."""

import json
import sqlite3
from pathlib import Path

from agents_status import (
    format_proposal_body,
    list_agents_files,
    parse_glab_issues,
    read_codegraph_stats,
)


def test_list_agents_files_skips_ignored_dirs(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("a\nb\n", encoding="utf-8")
    (tmp_path / "crates").mkdir()
    (tmp_path / "crates" / "AGENTS.md").write_text("c\n", encoding="utf-8")
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "AGENTS.md").write_text("ignored\n", encoding="utf-8")

    assert list_agents_files(tmp_path) == [("AGENTS.md", 2), ("crates/AGENTS.md", 1)]


def test_read_codegraph_stats(tmp_path: Path) -> None:
    assert read_codegraph_stats(tmp_path) is None
    cg_dir = tmp_path / ".codegraph"
    cg_dir.mkdir()
    con = sqlite3.connect(cg_dir / "codegraph.db")
    con.executescript(
        """
        CREATE TABLE files (path TEXT);
        CREATE TABLE nodes (id TEXT);
        CREATE TABLE edges (id INTEGER);
        INSERT INTO files VALUES ('a.py'), ('b.rs');
        INSERT INTO nodes VALUES ('n1'), ('n2'), ('n3');
        INSERT INTO edges VALUES (1);
        """
    )
    con.commit()
    con.close()

    assert read_codegraph_stats(tmp_path) == (2, 3, 1)


def test_parse_glab_issues_and_format_body() -> None:
    payload = json.dumps(
        [
            {
                "iid": 230,
                "title": "AGENTS.md (crates/AGENTS.md): mention cargo fmt",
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
        target="crates/AGENTS.md",
        friction="Hit clippy::too_many_lines in tests",
        proposal="Note --all-targets enforcement",
    )
    assert "`crates/AGENTS.md`" in body
    assert "/grill-me" in body

"""Unit tests for local `pytest-testmon` inner-loop runner (`tools/impact.py`)."""

from pathlib import Path

from impact import BLIND_SPOTS, _parse_jj_summary, build_commands, compute_impact


def _seed_workspace(tmp_path: Path, *, with_testmon_db: bool) -> Path:
    (tmp_path / "python" / "pgdorm" / "query").mkdir(parents=True)
    (tmp_path / "tools").mkdir(parents=True)
    (tmp_path / "examples").mkdir(parents=True)
    (tmp_path / "docs" / "guide").mkdir(parents=True)

    (tmp_path / "python" / "pgdorm" / "query" / "_select_cols.py").write_text(
        "def emit() -> str:\n    return 'x'\n", encoding="utf-8"
    )
    (tmp_path / "tools" / "ws.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tools" / "test_ws.py").write_text(
        "def test_ok() -> None:\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "examples" / "demo.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "docs" / "guide" / "queries.md").write_text("# Queries\n", encoding="utf-8")
    if with_testmon_db:
        (tmp_path / ".testmondata").write_bytes(b"sqlite-placeholder")
    return tmp_path


def test_compute_impact_and_command_ordering_with_testmon(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path, with_testmon_db=True)
    report = compute_impact(
        ws, files=["python/pgdorm/query/_select_cols.py", "docs/guide/queries.md"]
    )
    assert report.has_testmon_db is True
    assert report.source == "testmon"
    assert report.py_changed_code == ("python/pgdorm/query/_select_cols.py",)
    assert report.py_docs_tests == ("tests/docs/test_docsgen.py",)

    cmds = build_commands(report, include_integration=True)
    labels = [label for label, _, _ in cmds]
    # Static checks first, then unit/arch/typing, then integration, then docs
    assert labels == [
        "ruff check (changed)",
        "repo_lint",
        "unit/arch/typing (testmon)",
        "integration (testmon)",
        "docs (tests/docs/test_docsgen.py)",
    ]
    unit_argv = cmds[2][1]
    assert "--testmon-forceselect" in unit_argv
    assert "--testmon-nocollect" in unit_argv
    assert all("tmnet" not in arg for _, argv, _ in cmds for arg in argv)


def test_fallback_without_testmondata_and_non_python_rules(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path, with_testmon_db=False)
    report = compute_impact(
        ws, files=["python/pgdorm/query/_select_cols.py", "tools/ws.py", "examples/demo.py"]
    )
    assert report.has_testmon_db is False
    assert report.source == "full-fallback"
    assert report.tool_tests == ("tools/test_ws.py",)
    assert report.py_docs_tests == ("tests/docs/test_examples.py -k demo",)

    cmds = build_commands(report, include_integration=False)
    unit_step = next(argv for lbl, argv, _ in cmds if lbl.startswith("unit/arch/typing"))
    assert "--testmon-forceselect" not in unit_step
    assert len(BLIND_SPOTS) >= 3
    assert "blind_spots" in report.to_dict()


def test_parse_jj_summary_handles_modifies_and_renames() -> None:
    out = "M python/a.py\nA tools/b.py\nR {old.py => new.py}\n"
    assert _parse_jj_summary(out) == ["new.py", "python/a.py", "tools/b.py"]

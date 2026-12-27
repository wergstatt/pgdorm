"""Unit tests for span parsing, hunk-to-symbol seeding, diff parsing, and trace reconstruction."""

import importlib
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

_spans: Any = importlib.import_module("pgdorm.codegraph._query._spans")
_trace: Any = importlib.import_module("pgdorm.codegraph._query._trace")
_diff_parse: Any = importlib.import_module("pgdorm.codegraph._cli._diff_parse")
_query: Any = importlib.import_module("pgdorm.codegraph._query")

pytestmark = pytest.mark.unit


def _sym(name: str, path: str = "a.py", kind: str = "FUNCTION") -> Any:
    return _query.SymbolMatch(
        symbol_key=f"{path}::{name}",
        name=name,
        qualified_name=name,
        kind=kind,
        language="PYTHON",
        file_path=path,
        start_line=1,
        end_line=2,
        signature="",
        is_exported=True,
    )


def test_parse_and_merge_file_specs() -> None:
    assert _spans.parse_file_spec("   ") is None
    assert _spans.parse_file_spec("./") is None
    assert _spans.parse_file_spec("./python/a.py") == _spans.FileSpan(file_path="python/a.py")
    assert _spans.parse_file_spec("a.py:42") == _spans.FileSpan(
        file_path="a.py", ranges=((42, 42),)
    )
    assert _spans.parse_file_spec("a.py:20-10,55-60,~7") == _spans.FileSpan(
        file_path="a.py",
        ranges=((10, 20), (55, 60)),
        pure_deletions=(7,),
    )
    with pytest.raises(ValueError, match="Missing file path"):
        _spans.parse_file_spec(":10-20")
    with pytest.raises(ValueError, match="Invalid line span"):
        _spans.parse_file_spec("a.py:abc")

    merged = _spans.merge_file_specs(
        [
            "",
            "a.py:10-20",
            "a.py:30-40,~5",
            "b.py:1-5",
            "b.py",
            "b.py:9-12",
        ]
    )
    assert merged == (
        _spans.FileSpan(file_path="a.py", ranges=((10, 20), (30, 40)), pure_deletions=(5,)),
        _spans.FileSpan(file_path="b.py"),
    )


def test_select_span_seeds_prefers_innermost_and_strict_deletions() -> None:
    symbols = [
        ("file:t.py", "FILE", 1, 200),
        ("t.py::Table", "CLASS", 10, 180),
        ("t.py::Table.create", "METHOD", 20, 40),
        ("t.py::Table.drop", "METHOD", 60, 80),
    ]
    # Whole file returns all symbols.
    assert _spans.select_span_seeds(symbols, _spans.FileSpan(file_path="t.py")) == [
        "file:t.py",
        "t.py::Table",
        "t.py::Table.create",
        "t.py::Table.drop",
    ]
    # Editing inside a single method does NOT seed outer class Table.
    assert _spans.select_span_seeds(
        symbols, _spans.FileSpan(file_path="t.py", ranges=((25, 30),))
    ) == ["t.py::Table.create"]
    # Spanning two methods seeds both methods, not outer class Table.
    assert _spans.select_span_seeds(
        symbols, _spans.FileSpan(file_path="t.py", ranges=((25, 70),))
    ) == ["t.py::Table.create", "t.py::Table.drop"]
    # Editing class header outside methods seeds the class itself.
    assert _spans.select_span_seeds(
        symbols, _spans.FileSpan(file_path="t.py", ranges=((12, 14),))
    ) == ["t.py::Table"]
    # Editing module top-level outside all non-FILE symbols falls back to FILE.
    assert _spans.select_span_seeds(
        symbols, _spans.FileSpan(file_path="t.py", ranges=((1, 3),))
    ) == ["file:t.py"]
    # Pure deletion strictly straddling method start (20 <= 25 < 40) seeds method only.
    assert _spans.select_span_seeds(
        symbols, _spans.FileSpan(file_path="t.py", pure_deletions=(25,))
    ) == ["t.py::Table.create"]
    # Pure deletion right at method end_line (40) is NOT strictly inside method -> outer class.
    assert _spans.select_span_seeds(
        symbols, _spans.FileSpan(file_path="t.py", pure_deletions=(40,))
    ) == ["t.py::Table"]


def test_parse_unified_diff_spans_and_vcs_detection(tmp_path: Path) -> None:
    diff_text = (
        "diff --git a/python/a.py b/python/a.py\n"
        "--- a/python/a.py\n"
        "+++ b/python/a.py\t2026-01-01\n"
        "not a hunk\n"
        "@@ -10,2 +10 @@ def foo():\n"
        "@@ -20,3 +22,4 @@ def bar():\n"
        "@@ -35,2 +40,0 @@ def gone():\n"
        "diff --git a/python/deleted.py b/python/deleted.py\n"
        "--- a/python/deleted.py\n"
        "+++ /dev/null\n"
        "@@ -1,5 +0,0 @@\n"
        "diff --git a/python/new.py b/python/new.py\n"
        "--- /dev/null\n"
        "+++ b/python/new.py\n"
        "@@ -0,0 +1,3 @@\n"
        "@@ -10,0 +10,0 @@\n"
        "diff --git a/python/same.py b/python/same.py\n"
        "--- a/no_prefix.py\n"
        "+++ b/no_prefix.py\n"
        "@@ -1 +1 @@\n"
    )
    spans = _diff_parse.parse_unified_diff_spans(diff_text)
    assert spans == (
        "no_prefix.py:1",
        "python/a.py:10,22-25,~40",
        "python/deleted.py",
        "python/new.py:1-3,~10",
    )
    # Prefix without a/ or b/ passes through untouched; /dev/null hunk skipped.
    assert _diff_parse.parse_unified_diff_spans("--- /dev/null\n+++ /dev/null\n@@ -1 +1 @@\n") == ()
    assert _diff_parse.parse_unified_diff_spans("--- raw.py\n+++ raw.py\n@@ -5 +5 @@\n") == (
        "raw.py:5",
    )

    # VCS command selection: git default vs jj when .jj exists.
    git_dir = tmp_path / "git_repo"
    git_dir.mkdir()
    assert _diff_parse.detect_vcs_diff_command(git_dir) == ["git", "diff", "-U0"]
    assert _diff_parse.detect_vcs_diff_command(git_dir, rev="HEAD~1") == [
        "git",
        "diff",
        "-U0",
        "HEAD~1",
    ]
    jj_dir = tmp_path / "jj_repo"
    (jj_dir / ".jj").mkdir(parents=True)
    assert _diff_parse.detect_vcs_diff_command(jj_dir) == [
        "jj",
        "--no-pager",
        "diff",
        "--git",
        "--context=0",
    ]
    assert _diff_parse.detect_vcs_diff_command(jj_dir, rev="@-") == [
        "jj",
        "--no-pager",
        "diff",
        "--git",
        "--context=0",
        "-r",
        "@-",
    ]
    assert _diff_parse.detect_vcs_diff_command(jj_dir, stack=True) == [
        "jj",
        "--no-pager",
        "diff",
        "--git",
        "--context=0",
        "--from",
        "trunk()",
        "--to",
        "@",
    ]
    assert _diff_parse.detect_vcs_diff_command(jj_dir, from_rev="a", to_rev="b") == [
        "jj",
        "--no-pager",
        "diff",
        "--git",
        "--context=0",
        "--from",
        "a",
        "--to",
        "b",
    ]
    assert _diff_parse.detect_vcs_diff_command(git_dir, stack=True) == [
        "git",
        "diff",
        "-U0",
        "main..HEAD",
    ]
    assert _diff_parse.detect_vcs_diff_command(git_dir, from_rev="v1", to_rev="v2") == [
        "git",
        "diff",
        "-U0",
        "v1..v2",
    ]
    assert _diff_parse.detect_vcs_diff_command(git_dir, from_rev="v1") == [
        "git",
        "diff",
        "-U0",
        "v1",
    ]
    assert _diff_parse.detect_vcs_diff_command(git_dir, to_rev="v2") == [
        "git",
        "diff",
        "-U0",
        "HEAD~1..v2",
    ]

    seen: list[tuple[list[str], Path]] = []

    def _runner(argv: Sequence[str], *, cwd: Path) -> str:
        seen.append((list(argv), cwd))
        return diff_text

    assert _diff_parse.collect_diff_spans(jj_dir, rev="@", runner=_runner) == spans
    assert seen == [(["jj", "--no-pager", "diff", "--git", "--context=0", "-r", "@"], jj_dir)]

    # Empty post-commit `@` in jj auto-falls back to `@-` and reports diff_range="@-".
    calls: list[list[str]] = []

    def _empty_at_runner(argv: Sequence[str], *, cwd: Path) -> str:
        del cwd
        calls.append(list(argv))
        return "" if "-r" not in argv else "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n"

    fb_res = _diff_parse.collect_diff_result(jj_dir, runner=_empty_at_runner)
    assert fb_res.spans == ("x.py:1",)
    assert fb_res.diff_range == "@-"
    assert len(calls) == 2

    # When fallback `@-` fails (root commit), returns empty spans gracefully.
    def _fail_fb_runner(argv: Sequence[str], *, cwd: Path) -> str:
        del cwd
        if "-r" in argv:
            raise ValueError("no parent")
        return ""

    root_res = _diff_parse.collect_diff_result(jj_dir, runner=_fail_fb_runner)
    assert root_res.spans == ()
    assert root_res.diff_range == "@"

    # Git --stack falls back to HEAD~1..HEAD when `main` does not exist.
    def _git_stack_runner(argv: Sequence[str], *, cwd: Path) -> str:
        del cwd
        if "main..HEAD" in argv:
            raise ValueError("unknown revision main")
        return "--- a/g.py\n+++ b/g.py\n@@ -2 +2 @@\n"

    git_stack = _diff_parse.collect_diff_result(git_dir, stack=True, runner=_git_stack_runner)
    assert git_stack.spans == ("g.py:2",)
    assert git_stack.diff_range == "HEAD~1..HEAD"


def test_default_diff_runner_and_collect_diff_spans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff_out = _diff_parse._default_diff_runner(
        [sys.executable, "-c", "print('--- a/mod.py\\n+++ b/mod.py\\n@@ -1 +1 @@')"],
        cwd=tmp_path,
    )
    assert _diff_parse.parse_unified_diff_spans(diff_out) == ("mod.py:1",)

    with pytest.raises(ValueError, match="bad rev"):
        _diff_parse._default_diff_runner(
            [sys.executable, "-c", "import sys; sys.stderr.write('bad rev'); sys.exit(2)"],
            cwd=tmp_path,
        )
    with pytest.raises(ValueError, match="exit code 3"):
        _diff_parse._default_diff_runner(
            [sys.executable, "-c", "import sys; sys.exit(3)"],
            cwd=tmp_path,
        )
    with pytest.raises(ValueError, match="Diff command failed"):
        _diff_parse._default_diff_runner(
            ["pgdorm_nonexistent_vcs_binary_xyz"],
            cwd=tmp_path,
        )

    git_dir = tmp_path / "git_repo"
    git_dir.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_git = bin_dir / "git"
    fake_git.write_text(
        f"#!{sys.executable}\nprint('--- a/mod.py\\n+++ b/mod.py\\n@@ -1 +1 @@')\n",
        encoding="utf-8",
    )
    fake_git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    assert _diff_parse.collect_diff_spans(git_dir) == ("mod.py:1",)


def test_trace_path_reconstruction_and_step_assembly() -> None:
    calls_id = 3
    reads_id = 7
    hop1_rows = [
        ("a", "b", calls_id, 10),
        ("a", "b", calls_id, 10),  # duplicate edge deduplicated
        ("a", "c", calls_id, 12),
    ]
    hop1_edges = _trace._dedupe_hop_edges(hop1_rows)
    assert hop1_edges == [("a", "b", "CALLS", 10), ("a", "c", "CALLS", 12)]

    fwd_parent: dict[str, tuple[str, str, int] | None] = {"a": None}
    rev_parent: dict[str, tuple[str, str, int] | None] = {"e": None, "d": ("e", "READS_TABLE", 30)}
    meet, next_fwd = _trace._advance_frontier(hop1_edges, fwd_parent, rev_parent)
    assert meet is None
    assert next_fwd == ("b", "c")

    # Frontier cap bounds expansion without hiding meeting hits.
    _, capped = _trace._advance_frontier(
        [("b", "x", "CALLS", 1), ("b", "y", "CALLS", 2)],
        {"b": None},
        {},
        max_frontier=1,
    )
    assert capped == ("x",)

    # Cycle/revisit skipped; first meeting hit reconstructs shortest path across both halves.
    hop2_edges = _trace._dedupe_hop_edges(
        [("c", "b", calls_id, 14), ("b", "d", calls_id, 20), ("d", "e", reads_id, 30)]
    )
    hit, next_after_hit = _trace._advance_frontier(hop2_edges, fwd_parent, rev_parent)
    assert hit == "d"
    assert next_after_hit == ()
    path = _trace._reconstruct_meeting_path(hit, fwd_parent, rev_parent)
    assert path == [("a", "", 0), ("b", "CALLS", 10), ("d", "CALLS", 20), ("e", "READS_TABLE", 30)]

    hydrated = {"a": _sym("a"), "e": _sym("e")}
    assert (
        len(
            _trace._assemble_steps(
                [("a", "", 0), ("missing", "CALLS", 1), ("e", "CALLS", 2)],
                hydrated,
                include_tests=False,
            )
        )
        == 2
    )
    assert (
        _trace._assemble_steps(
            [("a", "", 0), ("t", "CALLS", 1)],
            {"a": _sym("a"), "t": _sym("t", path="tests/unit/test_a.py")},
            include_tests=False,
        )
        == ()
    )

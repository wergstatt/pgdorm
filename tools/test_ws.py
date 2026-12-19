"""Unit tests for `tools/ws.py`."""

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from ws import add_workspace, clean_workspaces, list_workspaces, main, seed_workspace


def _make_source(root: Path) -> Path:
    src = root / "source"
    (src / ".codegraph").mkdir(parents=True)
    (src / ".codegraph" / "codegraph.db").write_bytes(b"sqlite-db")
    ext_dir = src / "python" / "pgdorm"
    ext_dir.mkdir(parents=True)
    (ext_dir / "_pgdorm.abi3.so").write_bytes(b"so-abi3")
    (ext_dir / "_pgdorm.cpython-315-darwin.so").write_bytes(b"so-315")
    (ext_dir / "other.py").write_text("# not an extension\n", encoding="utf-8")
    return src


def test_seed_workspace_copies_db_and_extensions_and_skips_self(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    dst = tmp_path / "target"
    dst.mkdir()

    sync_calls: list[tuple[Path, Path]] = []

    def fake_sync(cg_bin: Path, target: Path) -> subprocess.CompletedProcess[str]:
        sync_calls.append((cg_bin, target))
        return subprocess.CompletedProcess([str(cg_bin), "sync", str(target)], 0, "", "")

    res = seed_workspace(
        target=dst,
        source=src,
        codegraph_bin=tmp_path / "codegraph",
        sync_runner=fake_sync,
    )
    assert res.copied_db is True
    assert res.copied_extensions == ("_pgdorm.abi3.so", "_pgdorm.cpython-315-darwin.so")
    assert res.synced_codegraph is True
    assert (dst / ".codegraph" / "codegraph.db").read_bytes() == b"sqlite-db"
    assert (dst / "python" / "pgdorm" / "_pgdorm.abi3.so").read_bytes() == b"so-abi3"
    assert not (dst / "python" / "pgdorm" / "other.py").exists()
    assert sync_calls == [(tmp_path / "codegraph", dst.resolve())]

    self_res = seed_workspace(target=src, source=src, sync_codegraph=False)
    assert self_res.copied_db is False
    assert self_res.copied_extensions == ()
    assert self_res.synced_codegraph is False


def test_seed_workspace_errors_on_missing_target_or_failed_sync(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    with pytest.raises(FileNotFoundError, match="does not exist"):
        seed_workspace(target=tmp_path / "missing", source=src, sync_codegraph=False)

    dst = tmp_path / "dst"
    dst.mkdir()

    def failing_sync(cg_bin: Path, _target: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([str(cg_bin)], 2, "", "sync boom")

    with pytest.raises(RuntimeError, match="codegraph sync failed"):
        seed_workspace(
            target=dst,
            source=src,
            codegraph_bin=tmp_path / "codegraph",
            sync_runner=failing_sync,
        )


def test_add_list_and_clean_workspaces(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    base = tmp_path / "ws-base"
    commands: list[list[str]] = []

    def fake_jj(args: Sequence[str], _cwd: Path) -> subprocess.CompletedProcess[str]:
        commands.append(list(args))
        if "add" in args:
            Path(args[-1]).mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(["jj", *args], 0, "", "")
        if "list" in args:
            return subprocess.CompletedProcess(["jj", *args], 0, "default: .\nalpha: /tmp/a\n", "")
        return subprocess.CompletedProcess(["jj", *args], 0, "", "")

    res = add_workspace(
        "alpha",
        rev="main",
        base=base,
        source=src,
        jj_root=src,
        sync_codegraph=False,
        runner=fake_jj,
    )
    assert res.copied_db is True
    assert (base / "alpha" / ".codegraph" / "codegraph.db").is_file()
    assert commands[0] == [
        "--no-pager",
        "workspace",
        "add",
        "--name",
        "alpha",
        "-r",
        "main",
        str(base / "alpha"),
    ]

    listed = list_workspaces(jj_root=src, runner=fake_jj)
    assert "alpha" in listed

    (base / "beta").mkdir()
    cleaned_one = clean_workspaces("alpha", base=base, jj_root=src, runner=fake_jj)
    assert cleaned_one.removed == ("alpha",)
    assert cleaned_one.forgotten_errors == ()
    assert not (base / "alpha").exists()
    assert (base / "beta").exists()

    cleaned_all = clean_workspaces(base=base, jj_root=src, runner=fake_jj)
    assert cleaned_all.removed == ("beta",)
    assert not (base / "beta").exists()


def test_clean_empty_base_and_invalid_names_and_cli_seed(tmp_path: Path) -> None:
    empty_res = clean_workspaces(base=tmp_path / "nonexistent")
    assert empty_res.removed == ()
    assert empty_res.forgotten_errors == ()

    with pytest.raises(ValueError, match="Invalid workspace name"):
        add_workspace("../escape", base=tmp_path)
    with pytest.raises(ValueError, match="Invalid workspace name"):
        clean_workspaces("a/b", base=tmp_path)

    src = _make_source(tmp_path)
    dst = tmp_path / "cli-target"
    dst.mkdir()
    rc = main(["seed", "--target", str(dst), "--source", str(src), "--no-sync"])
    assert rc == 0
    assert (dst / ".codegraph" / "codegraph.db").is_file()

"""Unit tests for `tools/ws.py`."""

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from ws import add_workspace, clean_workspaces, list_workspaces, main


def _make_source(root: Path) -> Path:
    src = root / "source"
    src.mkdir(parents=True)
    return src


def test_add_list_and_clean_workspaces(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    (src / ".testmondata").write_bytes(b"recorded-testmon-db")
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

    target = add_workspace(
        "alpha",
        rev="main",
        base=base,
        jj_root=src,
        runner=fake_jj,
    )
    assert target == (base / "alpha").resolve()
    assert target.is_dir()
    assert (target / ".testmondata").read_bytes() == b"recorded-testmon-db"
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


def test_clean_empty_base_and_invalid_names_and_cli_clean(tmp_path: Path) -> None:
    empty_res = clean_workspaces(base=tmp_path / "nonexistent")
    assert empty_res.removed == ()
    assert empty_res.forgotten_errors == ()

    with pytest.raises(ValueError, match="Invalid workspace name"):
        add_workspace("../escape", base=tmp_path)
    with pytest.raises(ValueError, match="Invalid workspace name"):
        clean_workspaces("a/b", base=tmp_path)

    rc = main(["clean", "--base", str(tmp_path / "missing")])
    assert rc == 0

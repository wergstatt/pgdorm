"""Unit tests for `tools/rust_cov_ffi.py`."""

import json
import zipfile
from pathlib import Path

import pytest

from rust_cov_ffi import (
    CovManifest,
    cargo_profraw_pattern,
    extract_so_from_wheel,
    parse_cargo_test_executables,
    read_manifest,
    write_manifest,
)


def test_parse_cargo_test_executables_filters_and_deduplicates() -> None:
    lines = "\n".join(
        [
            "not json",
            json.dumps({"reason": "build-script-executed"}),
            json.dumps(
                {
                    "reason": "compiler-artifact",
                    "profile": {"test": False},
                    "executable": "/tmp/not_a_test",
                }
            ),
            json.dumps(
                {
                    "reason": "compiler-artifact",
                    "profile": {"test": True},
                    "executable": "/tmp/b_test",
                }
            ),
            json.dumps(
                {
                    "reason": "compiler-artifact",
                    "profile": {"test": True},
                    "executable": "/tmp/a_test",
                }
            ),
            json.dumps(
                {
                    "reason": "compiler-artifact",
                    "profile": {"test": True},
                    "executable": "/tmp/a_test",
                }
            ),
        ]
    )
    assert parse_cargo_test_executables(lines) == (Path("/tmp/a_test"), Path("/tmp/b_test"))


def test_extract_so_from_wheel_and_manifest_roundtrip(tmp_path: Path) -> None:
    whl = tmp_path / "pgdorm-0.103.0-cp315-abi3t.whl"
    with zipfile.ZipFile(whl, "w") as zf:
        zf.writestr("pgdorm/__init__.py", "")
        zf.writestr("pgdorm/_pgdorm.abi3t.so", b"ELF-mock")

    extracted = extract_so_from_wheel(whl, tmp_path / "out")
    assert extracted.name == "_pgdorm.abi3t.so"
    assert extracted.read_bytes() == b"ELF-mock"

    manifest = CovManifest(so_path=extracted, test_bins=(Path("/tmp/t1"), Path("/tmp/t2")))
    manifest_file = tmp_path / "manifest.json"
    write_manifest(manifest_file, manifest)
    assert read_manifest(manifest_file) == manifest

    empty_whl = tmp_path / "empty.whl"
    with zipfile.ZipFile(empty_whl, "w") as zf:
        zf.writestr("pgdorm/__init__.py", "")
    with pytest.raises(FileNotFoundError, match="_pgdorm"):
        extract_so_from_wheel(empty_whl, tmp_path / "out2")


def test_cargo_profraw_pattern_is_always_absolute_for_relative_dirs() -> None:
    pattern = Path(cargo_profraw_pattern(Path("rust-prof")))
    assert pattern.is_absolute()
    assert pattern.name == "cargo-%p-%m.profraw"
    assert pattern.parent.name == "rust-prof"

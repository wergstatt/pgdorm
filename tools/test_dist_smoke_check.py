import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from dist_smoke_check import (
    MAX_RELEASE_WHEEL_MIB,
    MAX_SDIST_KIB,
    REQUIRED_DEV_WHEEL_PATTERNS,
    REQUIRED_RELEASE_WHEEL_PATTERNS,
    check_sdist,
    check_wheels,
    main,
)

_UNIVERSAL_WHEEL_NAME = "pgdorm-0.133.0-py3-none-any.whl"

_VALID_PKG_INFO = (
    "Metadata-Version: 2.4\n"
    "Name: pgdorm\n"
    "Version: 0.133.0\n"
    "Description-Content-Type: text/markdown\n"
    "Requires-Dist: psycopg>=3.3.10\n"
    "Requires-Dist: pydantic>=2.14.2\n"
    "Requires-Dist: typer>=0.29.1\n"
)


def _write_wheel(
    dist_dir: Path,
    name: str = _UNIVERSAL_WHEEL_NAME,
    *,
    include_py_typed: bool = True,
    include_metadata: bool = True,
    extra_entries: dict[str, bytes] | None = None,
) -> Path:
    path = dist_dir / name
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("pgdorm/__init__.py", "__version__ = '0.133.0'\n")
        if include_py_typed:
            zf.writestr("pgdorm/py.typed", "")
        if include_metadata:
            zf.writestr("pgdorm-0.133.0.dist-info/METADATA", _VALID_PKG_INFO)
        if extra_entries:
            for member_name, payload in extra_entries.items():
                zf.writestr(member_name, payload)
    return path


def _write_sdist(
    dist_dir: Path,
    name: str = "pgdorm-0.133.0.tar.gz",
    *,
    pkg_info: str | None = _VALID_PKG_INFO,
    extra_entries: dict[str, bytes] | None = None,
) -> Path:
    path = dist_dir / name
    prefix = name.removesuffix(".tar.gz")
    with tarfile.open(path, "w:gz") as tf:
        entries: dict[str, bytes] = {
            f"{prefix}/pyproject.toml": b'[project]\nname = "pgdorm"\n',
            f"{prefix}/python/pgdorm/__init__.py": b"__version__ = '0.133.0'\n",
        }
        if pkg_info is not None:
            entries[f"{prefix}/PKG-INFO"] = pkg_info.encode("utf-8")
        if extra_entries:
            entries.update(extra_entries)
        for member_name, payload in entries.items():
            info = tarfile.TarInfo(name=member_name)
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))
    return path


def test_release_and_dev_modes_accept_single_universal_wheel(tmp_path: Path) -> None:
    _write_sdist(tmp_path)
    _write_wheel(tmp_path)

    dev_wheels = check_wheels(tmp_path, mode="dev")
    rel_wheels = check_wheels(tmp_path, mode="release")
    assert len(dev_wheels) == len(REQUIRED_DEV_WHEEL_PATTERNS) == 1
    assert len(rel_wheels) == len(REQUIRED_RELEASE_WHEEL_PATTERNS) == 1
    assert main(["--dist-dir", str(tmp_path), "--mode", "dev"]) == 0
    assert main(["--dist-dir", str(tmp_path), "--mode", "release"]) == 0


def test_wheel_hygiene_checks_py_typed_metadata_native_and_size_budget(tmp_path: Path) -> None:
    missing_typed = tmp_path / "missing_typed"
    missing_typed.mkdir()
    _write_wheel(missing_typed, include_py_typed=False)
    with pytest.raises(AssertionError, match=r"missing pgdorm/py\.typed"):
        check_wheels(missing_typed, mode="dev")

    missing_meta = tmp_path / "missing_meta"
    missing_meta.mkdir()
    _write_wheel(missing_meta, include_metadata=False)
    with pytest.raises(AssertionError, match=r"missing \.dist-info/METADATA"):
        check_wheels(missing_meta, mode="dev")

    native_leak = tmp_path / "native_leak"
    native_leak.mkdir()
    _write_wheel(native_leak, extra_entries={"pgdorm/_native.so": b"elf"})
    with pytest.raises(AssertionError, match="Native/compiled files leaked"):
        check_wheels(native_leak, mode="release")

    oversized = tmp_path / "oversized"
    oversized.mkdir()
    blob = b"\x00" * (int(MAX_RELEASE_WHEEL_MIB * 1024 * 1024) + 1024)
    _write_wheel(oversized, extra_entries={"pgdorm/_blob.bin": blob})
    with pytest.raises(AssertionError, match=r"exceeds 1\.5 MiB budget"):
        check_wheels(oversized, mode="release")


def test_wheel_count_tag_and_mode_guards(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(AssertionError, match="Expected 1 dev wheel"):
        check_wheels(empty_dir, mode="dev")

    wrong_tag = tmp_path / "wrong_tag"
    wrong_tag.mkdir()
    _write_wheel(wrong_tag, "pgdorm-0.133.0-cp315-cp315-macosx_11_0_arm64.whl")
    with pytest.raises(AssertionError, match=r"Missing required release wheel.*py3-none-any\.whl"):
        check_wheels(wrong_tag, mode="release")

    two_wheels = tmp_path / "two_wheels"
    two_wheels.mkdir()
    _write_wheel(two_wheels, _UNIVERSAL_WHEEL_NAME)
    _write_wheel(two_wheels, "pgdorm-0.133.0-cp315-cp315-linux_x86_64.whl")
    with pytest.raises(AssertionError, match="Expected 1 release wheel"):
        check_wheels(two_wheels, mode="release")

    with pytest.raises(ValueError, match="Unsupported wheel validation mode"):
        check_wheels(tmp_path, mode="staging")


def test_sdist_hygiene_validates_entries_native_metadata_and_size(tmp_path: Path) -> None:
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    sdist = _write_sdist(clean_dir)
    assert check_sdist(clean_dir) == sdist

    missing_dir = tmp_path / "missing"
    missing_dir.mkdir()
    with pytest.raises(AssertionError, match="Expected 1 sdist"):
        check_sdist(missing_dir)

    leaked_dir = tmp_path / "leaked"
    leaked_dir.mkdir()
    _write_sdist(leaked_dir, extra_entries={"pgdorm-0.133.0/tests/test_leak.py": b"assert True\n"})
    with pytest.raises(AssertionError, match="Forbidden files leaked into sdist"):
        check_sdist(leaked_dir)

    for artifact in (
        "pgdorm-0.133.0/Cargo.toml",
        "pgdorm-0.133.0/src/lib.rs",
        "pgdorm-0.133.0/python/pgdorm/ext.so",
        "pgdorm-0.133.0/python/pgdorm/ext.pyd",
    ):
        native_dir = tmp_path / f"native_{Path(artifact).name}"
        native_dir.mkdir()
        _write_sdist(native_dir, extra_entries={artifact: b"x"})
        with pytest.raises(AssertionError, match="Native/compiled files leaked into sdist"):
            check_sdist(native_dir)

    no_pkg_info = tmp_path / "no_pkg_info"
    no_pkg_info.mkdir()
    _write_sdist(no_pkg_info, pkg_info=None)
    with pytest.raises(AssertionError, match="Expected 1 top-level PKG-INFO"):
        check_sdist(no_pkg_info)

    bad_meta = tmp_path / "bad_meta"
    bad_meta.mkdir()
    _write_sdist(bad_meta, pkg_info="Metadata-Version: 2.4\nName: pgdorm\n")
    with pytest.raises(AssertionError, match="sdist PKG-INFO missing"):
        check_sdist(bad_meta)

    huge_dir = tmp_path / "huge"
    huge_dir.mkdir()
    raw_huge = huge_dir / "pgdorm-0.133.0.tar.gz"
    raw_huge.write_bytes(b"\x00" * (int(MAX_SDIST_KIB * 1024) + 1024))
    with pytest.raises(AssertionError, match=rf"sdist exceeds {MAX_SDIST_KIB:.0f} KiB budget"):
        check_sdist(huge_dir)

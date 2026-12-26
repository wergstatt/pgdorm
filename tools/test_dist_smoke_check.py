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

_DEV_WHEEL_NAMES: tuple[str, ...] = (
    "pgdorm-0.121.0-cp314-abi3-manylinux_2_28_x86_64.whl",
    "pgdorm-0.121.0-cp315-abi3.abi3t-manylinux_2_28_x86_64.whl",
)

_RELEASE_WHEEL_NAMES: tuple[str, ...] = (
    "pgdorm-0.121.0-cp314-abi3-manylinux_2_28_x86_64.whl",
    "pgdorm-0.121.0-cp315-abi3.abi3t-manylinux_2_28_x86_64.whl",
    "pgdorm-0.121.0-cp314-abi3-manylinux_2_28_aarch64.whl",
    "pgdorm-0.121.0-cp315-abi3.abi3t-manylinux_2_28_aarch64.whl",
    "pgdorm-0.121.0-cp314-abi3-musllinux_1_2_x86_64.whl",
    "pgdorm-0.121.0-cp315-abi3.abi3t-musllinux_1_2_x86_64.whl",
    "pgdorm-0.121.0-cp314-abi3-musllinux_1_2_aarch64.whl",
    "pgdorm-0.121.0-cp315-abi3.abi3t-musllinux_1_2_aarch64.whl",
    "pgdorm-0.121.0-cp314-abi3-macosx_11_0_arm64.whl",
    "pgdorm-0.121.0-cp315-abi3.abi3t-macosx_11_0_arm64.whl",
    "pgdorm-0.121.0-cp314-abi3-win_amd64.whl",
    "pgdorm-0.121.0-cp315-abi3.abi3t-win_amd64.whl",
)

_VALID_PKG_INFO = (
    "Metadata-Version: 2.4\n"
    "Name: pgdorm\n"
    "Version: 0.121.0\n"
    "Description-Content-Type: text/markdown\n"
)


def _write_wheel(
    dist_dir: Path,
    name: str,
    *,
    include_py_typed: bool = True,
    include_metadata: bool = True,
    extra_bytes: bytes = b"",
) -> Path:
    path = dist_dir / name
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("pgdorm/__init__.py", "__version__ = '0.121.0'\n")
        if include_py_typed:
            zf.writestr("pgdorm/py.typed", "")
        if include_metadata:
            zf.writestr("pgdorm-0.121.0.dist-info/METADATA", _VALID_PKG_INFO)
        if extra_bytes:
            zf.writestr("pgdorm/_blob.bin", extra_bytes)
    return path


def _write_sdist(
    dist_dir: Path,
    name: str = "pgdorm-0.121.0.tar.gz",
    *,
    pkg_info: str | None = _VALID_PKG_INFO,
    extra_entries: dict[str, bytes] | None = None,
) -> Path:
    path = dist_dir / name
    prefix = name.removesuffix(".tar.gz")
    with tarfile.open(path, "w:gz") as tf:
        entries: dict[str, bytes] = {
            f"{prefix}/pyproject.toml": b'[project]\nname = "pgdorm"\n',
            f"{prefix}/python/pgdorm/__init__.py": b"__version__ = '0.121.0'\n",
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


def test_release_mode_accepts_all_twelve_platform_and_abi_wheels(tmp_path: Path) -> None:
    _write_sdist(tmp_path)
    for whl_name in _RELEASE_WHEEL_NAMES:
        _write_wheel(tmp_path, whl_name)

    wheels = check_wheels(tmp_path, mode="release")
    assert len(wheels) == len(REQUIRED_RELEASE_WHEEL_PATTERNS) == 12
    assert main(["--dist-dir", str(tmp_path), "--mode", "release"]) == 0


def test_release_mode_fails_when_macos_or_windows_wheel_is_missing(tmp_path: Path) -> None:
    for omit_name, pattern in (
        ("cp314-abi3-macosx_11_0_arm64", r"pgdorm-\*-cp314-abi3-\*macosx\*arm64\.whl"),
        ("cp315-abi3.abi3t-macosx_11_0_arm64", r"pgdorm-\*-cp315-abi3\.abi3t-\*macosx\*arm64\.whl"),
        ("cp314-abi3-win_amd64", r"pgdorm-\*-cp314-abi3-\*win_amd64\.whl"),
        ("cp315-abi3.abi3t-win_amd64", r"pgdorm-\*-cp315-abi3\.abi3t-\*win_amd64\.whl"),
    ):
        sub = tmp_path / omit_name
        sub.mkdir()
        for whl_name in _RELEASE_WHEEL_NAMES:
            if omit_name not in whl_name:
                _write_wheel(sub, whl_name)
        with pytest.raises(AssertionError, match=pattern):
            check_wheels(sub, mode="release")


@pytest.mark.parametrize(
    ("omit_token", "expected_pattern"),
    [
        ("cp314-abi3-manylinux_2_28_x86_64", r"pgdorm-\*-cp314-abi3-\*manylinux\*x86_64\.whl"),
        (
            "cp315-abi3.abi3t-manylinux_2_28_x86_64",
            r"pgdorm-\*-cp315-abi3\.abi3t-\*manylinux\*x86_64\.whl",
        ),
        ("cp314-abi3-manylinux_2_28_aarch64", r"pgdorm-\*-cp314-abi3-\*manylinux\*aarch64\.whl"),
        (
            "cp315-abi3.abi3t-manylinux_2_28_aarch64",
            r"pgdorm-\*-cp315-abi3\.abi3t-\*manylinux\*aarch64\.whl",
        ),
        ("cp314-abi3-musllinux_1_2_x86_64", r"pgdorm-\*-cp314-abi3-\*musllinux\*x86_64\.whl"),
        (
            "cp315-abi3.abi3t-musllinux_1_2_x86_64",
            r"pgdorm-\*-cp315-abi3\.abi3t-\*musllinux\*x86_64\.whl",
        ),
        ("cp314-abi3-musllinux_1_2_aarch64", r"pgdorm-\*-cp314-abi3-\*musllinux\*aarch64\.whl"),
        (
            "cp315-abi3.abi3t-musllinux_1_2_aarch64",
            r"pgdorm-\*-cp315-abi3\.abi3t-\*musllinux\*aarch64\.whl",
        ),
    ],
)
def test_release_mode_fails_when_any_linux_wheel_is_missing(
    tmp_path: Path,
    omit_token: str,
    expected_pattern: str,
) -> None:
    for whl_name in _RELEASE_WHEEL_NAMES:
        if omit_token not in whl_name:
            _write_wheel(tmp_path, whl_name)

    with pytest.raises(AssertionError, match=expected_pattern):
        check_wheels(tmp_path, mode="release")


def test_wheel_hygiene_checks_py_typed_metadata_and_size_budget(tmp_path: Path) -> None:
    missing_typed = tmp_path / "missing_typed"
    missing_typed.mkdir()
    _write_wheel(missing_typed, _DEV_WHEEL_NAMES[0], include_py_typed=False)
    _write_wheel(missing_typed, _DEV_WHEEL_NAMES[1])
    with pytest.raises(AssertionError, match=r"missing pgdorm/py\.typed"):
        check_wheels(missing_typed, mode="dev")

    missing_meta = tmp_path / "missing_meta"
    missing_meta.mkdir()
    _write_wheel(missing_meta, _DEV_WHEEL_NAMES[0], include_metadata=False)
    _write_wheel(missing_meta, _DEV_WHEEL_NAMES[1])
    with pytest.raises(AssertionError, match=r"missing \.dist-info/METADATA"):
        check_wheels(missing_meta, mode="dev")

    oversized = tmp_path / "oversized"
    oversized.mkdir()
    for idx, whl_name in enumerate(_RELEASE_WHEEL_NAMES):
        blob = b"\x00" * (int(MAX_RELEASE_WHEEL_MIB * 1024 * 1024) + 1024) if idx == 0 else b""
        _write_wheel(oversized, whl_name, extra_bytes=blob)
    with pytest.raises(AssertionError, match=r"exceeds 5\.0 MiB budget"):
        check_wheels(oversized, mode="release")


def test_dev_mode_requires_dual_abi_wheels_and_rejects_unknown_mode(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(AssertionError, match="Expected 2 dev wheels"):
        check_wheels(empty_dir, mode="dev")

    one_dir = tmp_path / "one"
    one_dir.mkdir()
    _write_wheel(one_dir, _DEV_WHEEL_NAMES[0])
    with pytest.raises(AssertionError, match="Expected 2 dev wheels"):
        check_wheels(one_dir, mode="dev")

    wrong_pair = tmp_path / "wrong_pair"
    wrong_pair.mkdir()
    _write_wheel(wrong_pair, "pgdorm-0.121.0-cp315-abi3.abi3t-manylinux_2_28_x86_64.whl")
    _write_wheel(wrong_pair, "pgdorm-0.121.0-cp315-abi3.abi3t-macosx_11_0_arm64.whl")
    with pytest.raises(AssertionError, match=r"Missing required dev wheel.*cp314-abi3"):
        check_wheels(wrong_pair, mode="dev")

    pair_dir = tmp_path / "pair"
    pair_dir.mkdir()
    _write_sdist(pair_dir)
    for whl_name in _DEV_WHEEL_NAMES:
        _write_wheel(pair_dir, whl_name)
    assert len(check_wheels(pair_dir, mode="dev")) == len(REQUIRED_DEV_WHEEL_PATTERNS) == 2
    assert main(["--dist-dir", str(pair_dir), "--mode", "dev"]) == 0

    _write_wheel(pair_dir, _RELEASE_WHEEL_NAMES[2])
    with pytest.raises(AssertionError, match="Expected 2 dev wheels"):
        check_wheels(pair_dir, mode="dev")

    with pytest.raises(ValueError, match="Unsupported wheel validation mode"):
        check_wheels(pair_dir, mode="staging")


def test_sdist_hygiene_validates_entries_metadata_and_size(tmp_path: Path) -> None:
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
    _write_sdist(leaked_dir, extra_entries={"pgdorm-0.121.0/tests/test_leak.py": b"assert True\n"})
    with pytest.raises(AssertionError, match="Forbidden files leaked into sdist"):
        check_sdist(leaked_dir)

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
    raw_huge = huge_dir / "pgdorm-0.121.0.tar.gz"
    raw_huge.write_bytes(b"\x00" * (int(MAX_SDIST_KIB * 1024) + 1024))
    with pytest.raises(AssertionError, match=rf"sdist exceeds {MAX_SDIST_KIB:.0f} KiB budget"):
        check_sdist(huge_dir)

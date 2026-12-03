from typing import Any

from docsgen.bench_footprint import chart_files, render_section

_MIB = 1024 * 1024


def _contender(
    label: str, *, orm: int, driver: int = 0, deps: int = 0, pkgs: int = 1
) -> dict[str, Any]:
    total = orm + driver + deps
    return {
        "label": label,
        "version": "1.0.0",
        "driver": "built-in" if driver == 0 else "asyncpg",
        "package_count": pkgs,
        "orm_wheel_bytes": orm,
        "driver_wheel_bytes": driver,
        "deps_wheel_bytes": deps,
        "total_wheel_bytes": total,
        "orm_unpacked_bytes": orm,
        "driver_unpacked_bytes": driver,
        "deps_unpacked_bytes": deps,
        "total_unpacked_bytes": total,
        "packages": [],
    }


_RESULTS: dict[str, Any] = {
    "generated_at": "snapshot",
    "environment": {"os": "os", "arch": "arm64", "python": "3", "wheel_tag": "tag"},
    "contender_order": ["pgdorm", "peer"],
    "contenders": {
        "pgdorm": _contender("pgdorm", orm=2 * _MIB, pkgs=1),
        "peer": _contender("Peer", orm=1 * _MIB, driver=2 * _MIB, deps=1 * _MIB, pkgs=4),
    },
}


def test_charts_render_required_install_breakdown() -> None:
    svgs = chart_files(_RESULTS).values()
    assert len(svgs) == 2
    for svg in svgs:
        assert "Required Install" in svg
        assert "2.00 MiB" in svg
        assert "4.00 MiB" in svg
        assert "1 package" in svg
        assert "4 packages" in svg


def test_summary_table_renders_base_install_columns() -> None:
    table = render_section("summary", _RESULTS)
    assert "| Optional Extras |" not in table
    assert "**2.00 MiB** | 2.00 MiB | 1 |" in table
    assert "**4.00 MiB** | 4.00 MiB | 4 |" in table

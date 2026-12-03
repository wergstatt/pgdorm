from typing import Any

from docsgen.bench_footprint import chart_files, extras_text, render_section

_MIB = 1024 * 1024


def _contender(label: str, *, total: int, extras: int = 0) -> dict[str, Any]:
    return {
        "label": label,
        "version": "1.0.0",
        "driver": "built-in" if extras else "asyncpg",
        "package_count": 1,
        "orm_wheel_bytes": total,
        "driver_wheel_bytes": 0,
        "deps_wheel_bytes": 0,
        "total_wheel_bytes": total,
        "orm_unpacked_bytes": total,
        "driver_unpacked_bytes": 0,
        "deps_unpacked_bytes": 0,
        "total_unpacked_bytes": total,
        "extras_label": "pydantic" if extras else "",
        "extras_wheel_bytes": extras,
        "extras_unpacked_bytes": extras,
        "extras_package_count": 2 if extras else 0,
        "packages": [],
    }


_RESULTS: dict[str, Any] = {
    "generated_at": "snapshot",
    "environment": {"os": "os", "arch": "arm64", "python": "3", "wheel_tag": "tag"},
    "contender_order": ["pgdorm", "peer"],
    "contenders": {
        "pgdorm": _contender("pgdorm", total=2 * _MIB, extras=3 * _MIB),
        "peer": _contender("Peer", total=4 * _MIB),
    },
}


def test_optional_extras_are_labelled_and_kept_out_of_the_total() -> None:
    pg = _RESULTS["contenders"]["pgdorm"]
    assert extras_text(pg) == "+3.00 MiB [pydantic]"
    assert extras_text(_RESULTS["contenders"]["peer"]) == ""


def test_charts_plot_base_and_extended_side_by_side() -> None:
    svgs = chart_files(_RESULTS).values()
    assert len(svgs) == 2
    for svg in svgs:
        assert "Base: ORM + PG driver + required deps" in svg
        assert "Extended: + opt-in runtime extras" in svg
        assert "2.00 MiB" in svg  # pgdorm base
        assert "5.00 MiB" in svg  # pgdorm base + extras
        assert "Peer extended: 4.00 MiB — no opt-in runtime extras" in svg


def test_summary_table_lists_extras_in_their_own_column() -> None:
    table = render_section("summary", _RESULTS)
    assert "| Optional Extras |" in table
    assert "**2.00 MiB** | 2.00 MiB | 1 | +3.00 MiB [pydantic] |" in table
    assert "| 1 | — |" in table

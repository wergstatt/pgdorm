"""Facade for benchmark Markdown tables, values, and theme-aware SVG bar charts."""

from docsgen.bench_chart_builders import chart_files
from docsgen.bench_charts import (
    BarRow,
    ChartSpec,
    DualBarRow,
    render_dual_chart,
    render_single_chart,
)
from docsgen.bench_fmt import (
    fmt_bytes,
    fmt_instr,
    fmt_instr_cell,
    fmt_ms,
    fmt_server_ms,
    instr_key,
    load_results,
    metric_parts,
    ordered_adapters,
    peer_range,
    ratio,
)
from docsgen.bench_tables import render_section
from docsgen.bench_values import render_value

__all__ = [
    "BarRow",
    "ChartSpec",
    "DualBarRow",
    "chart_files",
    "fmt_bytes",
    "fmt_instr",
    "fmt_instr_cell",
    "fmt_ms",
    "fmt_server_ms",
    "instr_key",
    "load_results",
    "metric_parts",
    "ordered_adapters",
    "peer_range",
    "ratio",
    "render_dual_chart",
    "render_section",
    "render_single_chart",
    "render_value",
]

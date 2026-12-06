"""Inline `<!-- dorm:benchval <key> -->` resolver from `bench/results.json`."""

from collections.abc import Callable
from typing import Any

from docsgen.bench_fmt import (
    MULT,
    fmt_bytes,
    fmt_instr,
    fmt_ms,
    instr_key,
    load_results,
    peer_range,
)

type _SpecialFn = Callable[[dict[str, Any], list[str]], str]
type _MetricFn = Callable[[dict[str, Any]], str]


def _pipeline_iqr_max_pct(adapters: dict[str, Any], _peers: list[str]) -> str:
    pcts = [
        100.0 * w["instructions_iqr"] / w["instructions_median"]
        for info in adapters.values()
        for w in (info["scenarios"]["pipeline_tx"]["work"],)
        if w.get("instructions_median") and w.get("instructions_iqr") is not None
    ]
    return f"{max(pcts):.1f}%" if pcts else "n/a"


def _rtts_range(scenario: str) -> _SpecialFn:
    def _fn(adapters: dict[str, Any], peers: list[str]) -> str:
        return peer_range([int(adapters[k]["scenarios"][scenario]["wire"]["rtts"]) for k in peers])

    return _fn


def _ratio_range(scenario: str, sub: str | None = None) -> _SpecialFn:
    def _extract(info: dict[str, Any]) -> dict[str, Any]:
        sc = info["scenarios"][scenario]
        return sc[sub] if sub is not None else sc

    def _fn(adapters: dict[str, Any], peers: list[str]) -> str:
        pg_v = instr_key(_extract(adapters["pgdorm"]))
        ratios = [instr_key(_extract(adapters[k])) / pg_v for k in peers if pg_v > 0]
        return f"{min(ratios):.0f}{MULT}\u2013{max(ratios):.0f}{MULT}"

    return _fn


def _bulk_insert_best_peer(adapters: dict[str, Any], peers: list[str]) -> str:
    best = min(instr_key(adapters[k]["scenarios"]["bulk_insert"]) for k in peers)
    return fmt_instr(int(best))


def _arrow_ingest_peak_py_range(adapters: dict[str, Any], peers: list[str]) -> str:
    peaks = [
        float(adapters[k]["scenarios"]["arrow_polars"]["ingest"]["memory"]["peak_py_bytes"])
        for k in peers
    ]
    return f"{fmt_bytes(min(peaks))}\u2013{fmt_bytes(max(peaks))}"


_SPECIAL_VALUES: frozendict[str, _SpecialFn] = frozendict(
    {
        "meta.pipeline_iqr_max_pct": _pipeline_iqr_max_pct,
        "pipeline_tx.peers.rtts_range": _rtts_range("pipeline_tx"),
        "rls_tenant_query.peers.rtts_range": _rtts_range("rls_tenant_query"),
        "nested_json_api.ratio_range": _ratio_range("nested_json_api"),
        "bulk_insert.best_peer.instr": _bulk_insert_best_peer,
        "arrow_polars.ingest.peers.peak_py_range": _arrow_ingest_peak_py_range,
        "arrow_polars.ingest.ratio_range": _ratio_range("arrow_polars", "ingest"),
    }
)


def _fmt_retained_bpr(item: dict[str, Any]) -> str:
    bpr = item["memory"]["retained_bytes_per_row"]
    return f"{float(bpr):.0f} B/row" if bpr is not None else "n/a"


_METRIC_FORMATTERS: frozendict[str, _MetricFn] = frozendict(
    {
        "instr": lambda item: fmt_instr(item["work"]["instructions_median"]),
        "rtts": lambda item: str(int(item["wire"]["rtts"])),
        "peak_py": lambda item: fmt_bytes(item["memory"]["peak_py_bytes"]),
        "wall_ms": lambda item: fmt_ms(float(item["work"]["wall_ms_median"])),
        "wall_iqr": lambda item: f"{float(item['work']['wall_ms_iqr']):.2f} ms",
        "retained_bpr": _fmt_retained_bpr,
    }
)


def render_value(key: str, data: dict[str, Any] | None = None) -> str:
    """Resolve an inline `<!-- dorm:benchval <key> -->` value straight from `bench/results.json`."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return "n/a"
    adapters = loaded["adapters"]
    peer_keys = [
        k for k in loaded.get("adapter_order", adapters) if k != "pgdorm" and k in adapters
    ]
    if special := _SPECIAL_VALUES.get(key):
        return special(adapters, peer_keys)

    parts = key.split(".")
    if len(parts) == 3:
        sc_name, orm, metric = parts
        item = adapters[orm]["scenarios"][sc_name]
    elif len(parts) == 4:
        sc_name, sub, orm, metric = parts
        item = adapters[orm]["scenarios"][sc_name][sub]
    else:
        raise KeyError(f"Unknown benchval key: {key!r}")

    fmt = _METRIC_FORMATTERS.get(metric)
    if fmt is None:
        raise KeyError(f"Unknown benchval metric in {key!r}")
    return fmt(item)

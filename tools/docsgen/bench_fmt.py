"""Shared benchmark result loading and formatting helpers for `docsgen`."""

import json
from pathlib import Path
from typing import Any

from docsgen.paths import BENCH_RESULTS

MULT = "\u00d7"


def load_results(path: Path = BENCH_RESULTS) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return None
    return data


def fmt_instr(n: int | None) -> str:
    if n is None:
        return "n/a"
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)


def fmt_bytes(n: int | float | None) -> str:
    if n is None:
        return "n/a"
    val = float(n)
    if val >= 1024 * 1024:
        return f"{val / (1024 * 1024):.2f} MiB"
    if val >= 1024:
        return f"{val / 1024:.1f} KiB"
    return f"{val:.0f} B"


def fmt_ms(ms: float) -> str:
    return f"{ms:.2f} ms" if ms < 100 else f"{ms:.1f} ms"


def fmt_server_ms(work: dict[str, Any]) -> str:
    val = work.get("server_ms_median")
    if not isinstance(val, (int, float)):
        return "n/a"
    return fmt_ms(float(val))


def fmt_instr_cell(work: dict[str, Any]) -> str:
    c_ins = work.get("instructions_median")
    s_ins = work.get("server_instructions_median")
    if isinstance(c_ins, int) and isinstance(s_ins, int):
        return f"**{fmt_instr(c_ins + s_ins)}** ({fmt_instr(c_ins)} + {fmt_instr(s_ins)})"
    return fmt_instr(c_ins)


def peer_range(values: list[int]) -> str:
    lo, hi = min(values), max(values)
    return str(lo) if lo == hi else f"{lo}\u2013{hi}"


def ratio(peer: float, base: float) -> str:
    if base <= 0:
        return "—"
    r = peer / base
    if abs(r - 1.0) < 0.05:
        return f"1.0{MULT}"
    return f"{r:.1f}{MULT}"


def ordered_adapters(data: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    order: list[str] = data.get("adapter_order", list(data.get("adapters", {})))
    raw: dict[str, dict[str, Any]] = data["adapters"]
    return [(k, raw[k]) for k in order if k in raw]


def metric_parts(work: dict[str, Any]) -> tuple[float, float, str]:
    c_ins = work.get("instructions_median")
    s_ins = work.get("server_instructions_median")
    if isinstance(c_ins, int) and c_ins > 0:
        if isinstance(s_ins, int):
            total = c_ins + s_ins
            lbl = f"{fmt_instr(total)} ({fmt_instr(c_ins)}+{fmt_instr(s_ins)})"
            return float(total), float(s_ins), lbl
        return float(c_ins), 0.0, f"{fmt_instr(c_ins)} instr"
    cpu_ms = float(work.get("cpu_ms_median", 0.0))
    return cpu_ms, 0.0, f"{fmt_ms(cpu_ms)} CPU"


def instr_key(sc: dict[str, Any]) -> float:
    w = sc["work"]
    tot = w.get("total_instructions_median")
    if isinstance(tot, int) and tot > 0:
        return float(tot)
    c_ins = w.get("instructions_median")
    s_ins = w.get("server_instructions_median")
    if isinstance(c_ins, int) and c_ins > 0:
        return float(c_ins + s_ins) if isinstance(s_ins, int) else float(c_ins)
    return float(w.get("cpu_ms_median") or 0.0)

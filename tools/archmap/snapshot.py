import json
from collections import Counter
from typing import Any

from archmap.paths import SNAPSHOT_JSON
from archmap.pygraph import GROUPS, group_of, python_graph
from archmap.rustgraph import cargo_available, crates

# The committed snapshot feeds the docs tables, so `docsgen check` needs neither grimp nor cargo.


def python_facts() -> dict[str, Any]:
    graph = python_graph()
    fan_in = Counter(e.dst for e in graph.edges if group_of(e.src) != group_of(e.dst))
    fan_out = Counter(e.src for e in graph.edges)
    return {
        "groups": {g: len(graph.members(g)) for g in GROUPS},
        "group_edges": [[s, d, n] for (s, d), n in sorted(graph.group_edges().items())],
        "fan_in": [[m, n] for m, n in sorted(fan_in.items(), key=lambda kv: (-kv[1], kv[0]))[:5]],
        "fan_out": [[m, n] for m, n in sorted(fan_out.items(), key=lambda kv: (-kv[1], kv[0]))[:5]],
    }


def cargo_facts() -> list[dict[str, Any]]:
    return [
        {"name": c.name, "internal": list(c.internal), "external": list(c.external)}
        for c in crates()
    ]


def build() -> dict[str, Any]:
    return {"python": python_facts(), "crates": cargo_facts()}


def dump(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, indent=2, sort_keys=True) + "\n"


def load() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(SNAPSHOT_JSON.read_text(encoding="utf-8"))
    return data


def drift() -> list[str]:
    """Snapshot sections that no longer match the live code (crates only when cargo exists)."""
    stored = load()
    stale = [] if stored.get("python") == python_facts() else ["python"]
    if cargo_available() and stored.get("crates") != cargo_facts():
        stale.append("crates")
    return stale

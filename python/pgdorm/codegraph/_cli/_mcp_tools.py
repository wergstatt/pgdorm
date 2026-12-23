"""MCP tool definitions and `initialize` instructions for `pgdorm-codegraph`."""

from pgdorm.codegraph._sync import BASE_WORKSPACE

MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_INSTRUCTIONS = (
    "# pgdorm-codegraph (PostgreSQL-backed code graph — auto-synced)\n\n"
    "Every `pgdorm_cg_*` tool automatically syncs dirty edits via a fast stat-cached "
    "Copy-on-Write overlay (~10ms clean, ~200ms dirty) and prefixes responses with a "
    "`[cg: <ws> | ...]` freshness header.\n\n"
    "## Daily-Driver Tools (prefer over multi-turn grep + read_file)\n"
    "- `pgdorm_cg_explore(query)` — Code-first search returning verbatim snippets, "
    "code callers, callees, and PyO3 FFI bindings in one round-trip "
    "(pass `include_docs=true` / `include_tests=true` only when needed).\n"
    "- `pgdorm_cg_node(symbol)` — Pass a symbol name for snippet/callers/callees, OR a "
    "file path (`python/pgdorm/.../file.py`) for a compact structural outline with line "
    "ranges, complexity, and caller counts.\n"
    "- `pgdorm_cg_callers(symbol, scope='code', show_snippets=true)` — Find exact "
    "callsites (filtered to code/tests/docs) before changing signatures or deleting helpers.\n"
    "- `pgdorm_cg_affected()` — Zero-argument post-edit check: auto-diffs `jj`/`git`, "
    "lists changed symbols, warns on newly unreferenced private helpers, and outputs "
    "exact minimal `cargo test` / `pytest` / `ruff` commands.\n"
    "- `pgdorm_cg_impact(symbol)` / `pgdorm_cg_trace(source, target)` — Cross-layer "
    "Rust <-> `_pgdorm.pyi` <-> Python <-> tests/docs impact and shortest path.\n"
    "- Pass `project_path` when working inside a secondary `/tmp/pgdorm-ws/<ws>` checkout.\n"
    "- Use `grep` directly for literal error strings or non-indexed configs (TOML/YAML/JSON)."
)


def _common_props() -> dict[str, object]:
    return {
        "workspace": {"type": "string", "default": BASE_WORKSPACE},
        "project_path": {
            "type": "string",
            "description": "Optional checkout root (e.g. secondary jj workspace path).",
        },
        "auto_sync": {
            "type": "boolean",
            "default": True,
            "description": "Auto-sync dirty files before querying (default true).",
        },
    }


MCP_TOOLS: tuple[dict[str, object], ...] = (
    {
        "name": "pgdorm_cg_explore",
        "description": (
            "Code-first overview: verbatim snippets, code callers, callees, and PyO3 FFI hops "
            "(auto-synced; excludes docs/tests by default when code matches exist)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 5},
                "include_docs": {"type": "boolean", "default": False},
                "include_tests": {"type": "boolean", "default": False},
                **_common_props(),
            },
            "required": ["query"],
        },
    },
    {
        "name": "pgdorm_cg_node",
        "description": (
            "Inspect one symbol (snippet/outline + partitioned code/test/doc callers) OR pass "
            "a file path (`python/.../file.py`) for a compact structural file outline."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "include_code": {"type": "boolean", "default": True},
                **_common_props(),
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "pgdorm_cg_search",
        "description": (
            "Paginated hybrid FTS + substring symbol search across Rust, Python, and docs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
                "offset": {"type": "integer", "default": 0},
                **_common_props(),
            },
            "required": ["query"],
        },
    },
    {
        "name": "pgdorm_cg_callers",
        "description": (
            "Find direct callers/referencers of a symbol, ordered code-first with optional "
            "scope filter ('all'|'code'|'tests'|'docs') and inline callsite snippets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "scope": {
                    "type": "string",
                    "enum": ["all", "code", "tests", "docs"],
                    "default": "all",
                },
                "show_snippets": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 50},
                "offset": {"type": "integer", "default": 0},
                **_common_props(),
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "pgdorm_cg_callees",
        "description": "Find direct callees/targets referenced by a symbol.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "scope": {
                    "type": "string",
                    "enum": ["all", "code", "tests", "docs"],
                    "default": "all",
                },
                "show_snippets": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 50},
                "offset": {"type": "integer", "default": 0},
                **_common_props(),
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "pgdorm_cg_impact",
        "description": "Compute transitive Rust/FFI/Python/test/doc impact of a symbol.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "max_depth": {"type": "integer", "default": 4},
                **_common_props(),
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "pgdorm_cg_affected",
        "description": (
            "Map changed files/spans (defaults to live `jj`/`git` diff when `files` is omitted) "
            "to changed symbols, unreferenced dead-helper warnings, affected crates/FFI/tests, "
            "and ready-to-run minimal inner-loop commands."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "files": {"type": "array", "items": {"type": "string"}},
                "diff": {"type": "boolean", "default": True},
                "rev": {"type": "string"},
                "max_depth": {"type": "integer", "default": 4},
                **_common_props(),
            },
        },
    },
    {
        "name": "pgdorm_cg_trace",
        "description": "Find the shortest cross-layer dependency path between two symbols.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "target": {"type": "string"},
                "direction": {
                    "type": "string",
                    "enum": ["both", "forward", "reverse"],
                    "default": "both",
                },
                "max_depth": {"type": "integer", "default": 6},
                "include_tests": {"type": "boolean", "default": False},
                **_common_props(),
            },
            "required": ["source", "target"],
        },
    },
    {
        "name": "pgdorm_cg_schema",
        "description": "Inspect PG_TABLE models, columns, constraints, FKs, readers, and writers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                **_common_props(),
            },
        },
    },
    {
        "name": "pgdorm_cg_audit",
        "description": (
            "Audit multi-write untransacted mutations, Rung-2 escape hatches, unreferenced PG "
            "columns, duplicate PG tables, live models in migrations, uncovered SQL shapes, and "
            "complexity/churn hotspots."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_common_props(),
            },
        },
    },
)

MCP_TOOL_NAMES: tuple[str, ...] = tuple(str(t.get("name", "")) for t in MCP_TOOLS)

import tomllib
from collections.abc import Mapping
from typing import Any

from archmap.metrics import load_budget
from archmap.paths import PYPROJECT
from archmap.pygraph import GROUPS
from archmap.snapshot import load

# Renderers for the `<!-- dorm:arch <section> -->` regions on docs/backstage/architecture.md.
# They read only committed files (snapshot.json, budget.toml, pyproject.toml).

_TYPES = {"private_modules": "private modules", "acyclic_siblings": "acyclic siblings"}
_GROUP_SET = frozenset(GROUPS)


def _short(group: str) -> str:
    return "pgdorm" if group == "pgdorm" else group.removeprefix("pgdorm.")


def render_contracts() -> str:
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"]["importlinter"]
    rows = ["| Contract | import-linter type |", "| :--- | :--- |"]
    for c in config["contracts"]:
        rows.append(f"| {c['name']} | `{_TYPES.get(c['type'], c['type'])}` |")
    return "\n".join(rows)


def _ranked_modules(pairs: list[list[Any]]) -> str:
    return ", ".join(f"`{m}` ({n})" for m, n in pairs)


def render_coupling() -> str:
    facts = load()["python"]
    deps: dict[str, set[str]] = {}
    users: dict[str, set[str]] = {}
    for src, dst, _ in facts["group_edges"]:
        if src not in _GROUP_SET or dst not in _GROUP_SET:
            continue
        deps.setdefault(src, set()).add(dst)
        users.setdefault(dst, set()).add(src)
    rows = [
        "| Package | Modules | Imports (efferent, Ce) | Imported by (afferent, Ca) | Instability |",
        "| :--- | ---: | :--- | ---: | ---: |",
    ]
    for group in reversed(GROUPS):
        ce, ca = len(deps.get(group, ())), len(users.get(group, ()))
        inst = f"{ce / (ca + ce):.2f}" if ca + ce else "—"
        targets = sorted(deps.get(group, ()), key=GROUPS.index, reverse=True)
        imports = ", ".join(f"`{_short(d)}`" for d in targets) or "—"
        mod_count = facts["groups"].get(group, 0)
        rows.append(f"| `{_short(group)}` | {mod_count} | {imports} | {ca} | {inst} |")
    return "\n".join(
        [
            *rows,
            "",
            f"**Most imported from other packages:** {_ranked_modules(facts['fan_in'])}.",
            "",
            f"**Widest importers:** {_ranked_modules(facts['fan_out'])}.",
        ]
    )


def _ranked(entries: Mapping[str, int]) -> list[tuple[str, int]]:
    return sorted(entries.items(), key=lambda kv: (-kv[1], kv[0]))


def render_budget() -> str:
    b = load_budget()
    lim = b.limits
    extras = "".join(
        [
            f", typing `Any` ≤ {lim.typing_any}" if lim.typing_any is not None else "",
            f", `# ty: ignore` ≤ {lim.ty_ignores}" if lim.ty_ignores is not None else "",
            (
                f", public `object` ≤ {lim.typing_public_objects}"
                if lim.typing_public_objects is not None
                else ""
            ),
        ]
    )
    return "\n".join(
        [
            f"- **Parameter count:** {len(b.function_args_caps)} public Python API functions take "
            f"more than {b.function_args} parameters (0 internal/tools/bench exceptions).",
            f"- **Cognitive complexity:** 0 exceptions — every Python function scores "
            f"≤ {b.function_cognitive} (hard rule).",
            f"- **Typing & surface caps:** typing casts ≤ {lim.typing_casts}{extras}, "
            f"`pgdorm.__all__` ≤ {lim.public_api_root}, "
            f"`pgdorm.migrate.__all__` ≤ {lim.public_api_migrate}.",
            f"- **Coverage floors:** SQL AST branches ≥ {b.sql_branch_cov:.1f}%, "
            f"docs example branches ≥ {b.docs_branch_cov:.1f}%.",
            *(
                [
                    "- **Package line caps (`[package_lines]`):** "
                    + ", ".join(f"`{layer}` ≤ {cap:,}" for layer, cap in b.package_lines.items())
                    + f" (total cap {sum(b.package_lines.values()):,} lines).",
                ]
                if b.package_lines
                else []
            ),
            "",
            '<details markdown="1">',
            "<summary>Grandfathered functions (parameter-count caps)</summary>",
            "",
            "| Function | Cap |",
            "| :--- | ---: |",
            *(f"| `{k.removeprefix('python/')}` | {v} |" for k, v in _ranked(b.function_args_caps)),
            "",
            "</details>",
        ]
    )


SECTIONS = {
    "contracts": render_contracts,
    "coupling": render_coupling,
    "budget": render_budget,
}


def render_section(name: str) -> str:
    return SECTIONS[name]()

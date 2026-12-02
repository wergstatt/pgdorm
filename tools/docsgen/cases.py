"""Case-study pages: adoption ladders rendered from the captured outcomes in `tests/cases/`."""

import ast
import json
import tomllib
from pathlib import Path
from typing import Protocol

from docsgen.paths import REPO_ROOT, rel_link
from docsgen.regions import Region

CASES_DIR = REPO_ROOT / "tests" / "cases"
ISSUES_URL = "https://gitlab.com/wergstatt/pgdorm/-/issues"
_ICON = {
    "pass": "✅",
    "fail": "❌",
    "partial": "🟡",
    "applied": "🟡",
    "out_of_scope": "⚪",
    "by_design": "⚪",
}


def issue_links(numbers: list[int]) -> str:
    return ", ".join(f"[#{n}]({ISSUES_URL}/{n})" for n in numbers) or "—"


def case_meta(case: str) -> dict[str, object]:
    return tomllib.loads((CASES_DIR / case / "case.toml").read_text(encoding="utf-8"))


def _ladder_data(case: str) -> dict[str, dict[str, object]]:
    path = CASES_DIR / case / "__captured__" / "ladder.json"
    data: dict[str, dict[str, object]] = json.loads(path.read_text(encoding="utf-8"))
    return data


def outcome(case: str, rung: str) -> dict[str, object]:
    return _ladder_data(case)[rung]


def replay_outcomes(case: str) -> dict[str, dict[str, object]]:
    return {
        k.removeprefix("4_replay/"): v
        for k, v in sorted(_ladder_data(case).items())
        if k.startswith("4_replay/")
    }


def ports_summary(case: str) -> tuple[int, int]:
    """(ported, listed) interfaces: listed in interfaces.toml, gaps read statically from GAPS."""
    listed = tomllib.loads((CASES_DIR / case / "interfaces.toml").read_text("utf-8"))["interface"]
    gaps: set[str] = set()
    for module in (CASES_DIR / case).glob("*.py"):
        for node in ast.parse(module.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "GAPS":
                assert node.value is not None
                gaps |= set(ast.literal_eval(node.value))
    return len(listed) - len(gaps), len(listed)


def _replay_cell(case: str) -> tuple[str, str]:
    steps = replay_outcomes(case).values()
    changing = [s for s in steps if s["outcome"] != "no table change"]
    done = sum(1 for s in changing if s["outcome"] == "reproduced")
    status = "pass" if done == len(changing) else "partial"
    return status, f"{done} of {len(changing)} schema-changing migrations re-derived exactly"


def _passing_detail(rung: str, data: dict[str, object], info: dict[str, object]) -> str | None:
    if rung == "7_their_code":
        summary = info.get("summary") or data.get("summary")
        if summary:
            return str(summary)
        tasks = data.get("tasks_run", [])
        assert isinstance(tasks, list)
        return f"{len(tasks)} tasks ran through upstream's own worker"
    if rung == "2_bind" and not data.get("detail"):
        return "0 planned DDL operations"
    if rung == "3_fresh_build" and not data.get("detail"):
        if "planned_ops" in data:
            return f"{data['planned_ops']} DDL ops applied cleanly"
        return "Clean fresh-schema build"
    return None


def _rung_cell(case: str, rung: str, info: dict[str, object]) -> tuple[str, str]:
    if rung == "4_replay":
        return _replay_cell(case)
    all_data = _ladder_data(case)
    if rung == "6_ports" and rung not in all_data:
        ported, listed = ports_summary(case)
        return ("pass" if ported == listed else "partial"), f"{ported} of {listed} data paths"
    data = all_data[rung]
    if rung == "6_ports":
        done, missing = data.get("ported", []), data.get("not_ported", {})
        assert isinstance(done, list)
        assert isinstance(missing, dict)
        total = len(done) + len(missing)
        return str(data["status"]), f"{len(done)} of {total} named queries, each graded upstream"
    status = str(data.get("status", "fail"))
    if status == "pass":
        override = _passing_detail(rung, data, info)
        if override is not None:
            return "pass", override
    if rung == "1_audit":
        unmanaged = data.get("unmanaged", {})
        assert isinstance(unmanaged, dict)
        kept = ", ".join(f"{n} {kind.replace('_', ' ')}" for kind, n in unmanaged.items() if n)
        return status, f"{data['tables']} tables; left untouched: {kept or 'nothing'}"
    if rung == "5_assimilate" and status == "applied":
        app = data.get("application", {})
        assert isinstance(app, dict)
        broken = [name for name, result in app.items() if result != "works"]
        return status, f"applied; still broken: {', '.join(broken) or 'nothing'}"
    return status, str(data.get("detail", ""))


def render_ladder(src: Path, case: str) -> str:
    _ = src
    meta = case_meta(case)
    rungs = meta["rungs"]
    assert isinstance(rungs, dict)
    rows = ["| Status | Rung | Today | Blocked by |", "| :---: | :--- | :--- | :--- |"]
    replay = meta.get("replay", {})
    assert isinstance(replay, dict)
    replay_issues = sorted({n for ns in replay.values() for n in ns})
    for rung, info in rungs.items():
        status, detail = _rung_cell(case, rung, info)
        by_design = info.get("by_design") or info.get("out_of_scope")
        if by_design and status != "pass":
            status = "by_design"
        numbers = list(info.get("issues", [])) or (replay_issues if rung == "4_replay" else [])
        notes: list[str] = []
        if by_design:
            notes.append(f"By design: {by_design}")
        if numbers and status != "pass":
            notes.append(issue_links(numbers))
        blocked = "; ".join(notes) or "—"
        detail = detail.split("]: ", 1)[-1].replace("|", "\\|")
        rows.append(f"| {_ICON.get(status, '❔')} | {info['title']} | {detail} | {blocked} |")
    return "\n".join(rows)


def render_replay(src: Path, case: str) -> str:
    _ = src
    meta = case_meta(case)
    explained = meta.get("replay", {})
    assert isinstance(explained, dict)
    steps = replay_outcomes(case)
    counts = {k: sum(1 for s in steps.values() if s["outcome"] == k) for k in
              ("reproduced", "no table change", "differs", "failed")}  # fmt: skip
    lines = [
        f"**{counts['reproduced']} reproduced · {counts['no table change']} touched no tables "
        f"· {counts['failed'] + counts['differs']} not yet** (every upstream migration after the "
        f"initial schema: {len(steps)})",
        "",
        "| Upstream migration | What stopped pgdorm | Issues |",
        "| :--- | :--- | :--- |",
    ]
    for name, step in steps.items():
        if step["outcome"] in {"failed", "differs"}:
            detail = str(step.get("detail", f"{step.get('residual_ops')} ops left after replay"))
            detail = detail.split("]: ", 1)[-1].replace("|", "\\|")
            lines.append(f"| `{name}` | {detail} | {issue_links(list(explained.get(name, [])))} |")
    return "\n".join(lines)


def render_case_links(src: Path, case: str) -> str:
    folder = CASES_DIR / case
    ports = str(case_meta(case).get("ports", "crm.py"))
    links = [
        ("Adoption ladder tests", folder / "test_ladder.py"),
        ("Data-path ports", folder / ports),
        ("Port tests and oracles", folder / "test_ports.py"),
        ("Upstream's own code on pgdorm", folder / "test_their_code.py"),
        ("Bind models (scaffold output)", folder / "models.py"),
        ("Recorded SQL of every port", folder / "__wire__"),
        ("Captured ladder outcomes", folder / "__captured__" / "ladder.json"),
        ("Pinned upstream sources", folder / "source.toml"),
    ]
    return "\n".join(
        f"- [{label}]({rel_link(src, path)})" for label, path in links if path.exists()
    )


def render_issues(src: Path, case: str) -> str:
    _ = src
    titles = case_meta(case).get("issues", {})
    assert isinstance(titles, dict)
    rows = ["| Issue | Gap found while adopting this case |", "| :--- | :--- |"]
    rows += [
        f"| {issue_links([int(n)])} | {t} |"
        for n, t in sorted(titles.items(), key=lambda kv: int(kv[0]))
    ]
    return "\n".join(rows)


class _HasSrc(Protocol):
    @property
    def src(self) -> Path: ...


def _ladder(ctx: _HasSrc, region: Region) -> str:
    return render_ladder(ctx.src, region.positional[0])


def _replay(ctx: _HasSrc, region: Region) -> str:
    return render_replay(ctx.src, region.positional[0])


def _links(ctx: _HasSrc, region: Region) -> str:
    return render_case_links(ctx.src, region.positional[0])


def _issues(ctx: _HasSrc, region: Region) -> str:
    return render_issues(ctx.src, region.positional[0])


RENDERERS = {
    "case-ladder": _ladder,
    "case-replay": _replay,
    "case-links": _links,
    "case-issues": _issues,
}

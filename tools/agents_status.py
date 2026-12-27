"""Visibility dashboard and proposal helper for `AGENTS.md` governance.

Shows open GitLab issues labeled `agents-md`, current `AGENTS.md` file sizes,
and CodeGraph index stats so the user can review queued proposals in a
`/grill-me` session.

Usage:
    uv run --no-sync python tools/agents_status.py
    uv run --no-sync python tools/agents_status.py propose \
        --target python/pgdorm/AGENTS.md \
        --title "Document X" \
        --friction "Hit Y at file:line" \
        --proposal "Add 1-line rule Z"
"""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from cg_offline import extract_repository

REPO_ROOT = Path(__file__).resolve().parent.parent
GITLAB_REPO = "wergstatt/pgdorm"
AGENTS_LABEL = "agents-md"
_CG_DSN_ENV = "PGDORM_CODEGRAPH_DSN"

app = typer.Typer(
    name="agents_status.py",
    help="Inspect queued AGENTS.md proposals and codebase-accessibility status.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@dataclass(frozen=True, kw_only=True, slots=True)
class AgentsProposal:
    iid: int
    title: str
    web_url: str
    created_at: str


def list_agents_files(root: Path = REPO_ROOT) -> list[tuple[str, int]]:
    """Return sorted `(rel_path, line_count)` for all `AGENTS.md` files in the repo."""
    results: list[tuple[str, int]] = []
    for path in sorted(root.rglob("AGENTS.md")):
        rel_parts = path.relative_to(root).parts
        if any(p.startswith(".") or p == "target" for p in rel_parts[:-1]):
            continue
        rel = path.relative_to(root).as_posix()
        lines = len(path.read_text(encoding="utf-8").splitlines())
        results.append((rel, lines))
    return results


async def _query_live_codegraph_stats(dsn: str, root: Path) -> tuple[int, int, int] | None:
    from pgdorm.codegraph import codegraph_status, detect_workspace_context  # noqa: PLC0415
    from pgdorm.runtime import Pool  # noqa: PLC0415

    repo_key, workspace = detect_workspace_context(root)
    try:
        async with await Pool.connect(dsn, max_size=1) as pool:
            st = await codegraph_status(pool, repo_key=repo_key, workspace=workspace)
    except Exception:  # noqa: BLE001
        return None
    if not st.indexed:
        return None
    return (st.file_count, st.node_count, st.edge_count)


def read_codegraph_stats(
    root: Path = REPO_ROOT,
    *,
    dsn: str | None = None,
) -> tuple[int, int, int] | None:
    """Return `(files, nodes, edges)` from `_pgdc` CodeGraph or offline extraction."""
    resolved_dsn = (dsn if dsn is not None else os.environ.get(_CG_DSN_ENV, "")).strip()
    if resolved_dsn:
        live = asyncio.run(_query_live_codegraph_stats(resolved_dsn, root))
        if live is not None:
            return live
    extracted = extract_repository(root)
    if not extracted.files:
        return None
    return (len(extracted.files), len(extracted.symbols), len(extracted.edges))


def parse_glab_issues(raw_json: str) -> list[AgentsProposal]:
    """Parse JSON returned by `glab issue list --output json`."""
    data = json.loads(raw_json)
    if not isinstance(data, list):
        return []
    proposals: list[AgentsProposal] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        proposals.append(
            AgentsProposal(
                iid=int(item.get("iid", 0)),
                title=str(item.get("title", "")),
                web_url=str(item.get("web_url", "")),
                created_at=str(item.get("created_at", ""))[:10],
            )
        )
    return proposals


def fetch_open_proposals(repo: str = GITLAB_REPO) -> tuple[list[AgentsProposal], str | None]:
    """Fetch open `agents-md` issues from GitLab via `glab`."""
    proc = subprocess.run(
        [
            "glab",
            "issue",
            "list",
            "--repo",
            repo,
            "--label",
            AGENTS_LABEL,
            "--output",
            "json",
            "--per-page",
            "50",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"glab exited {proc.returncode}"
        return [], err
    return parse_glab_issues(proc.stdout), None


def format_proposal_body(*, target: str, friction: str, proposal: str) -> str:
    """Format a structured GitLab issue description for `/grill-me` review."""
    return (
        f"## Target\n`{target}`\n\n"
        f"## Observed Friction\n{friction.strip()}\n\n"
        f"## Proposed Change\n{proposal.strip()}\n\n"
        "## Review Gate\nHeld for user `/grill-me` review before editing `AGENTS.md`.\n"
    )


def status(*, root: Path = REPO_ROOT, repo: str = GITLAB_REPO) -> int:
    """Show AGENTS.md files, CodeGraph index stats, and queued GitLab proposals."""
    resolved = root.resolve()
    files = list_agents_files(resolved)
    print(f"AGENTS.md hierarchy ({len(files)} files):")
    for rel, lines in files:
        print(f"  {rel:<30} {lines:>4} lines")

    stats = read_codegraph_stats(resolved)
    if stats is None:
        print("\nCodeGraph index: not initialized (run `pgdorm-codegraph sync`)")
    else:
        print(f"\nCodeGraph index: {stats[0]:,} files, {stats[1]:,} nodes, {stats[2]:,} edges")

    proposals, err = fetch_open_proposals(repo)
    if err is not None:
        print(f"\nQueued `agents-md` proposals: unavailable ({err})", file=sys.stderr)
        return 1

    print(f"\nQueued `agents-md` proposals ({len(proposals)} open on {repo}):")
    if not proposals:
        print("  (none — all caught up)")
    else:
        for prop in proposals:
            print(f"  #{prop.iid:<4} [{prop.created_at}] {prop.title}")
            print(f"        {prop.web_url}")
        print("\nTip: start a `/grill-me` session to review and apply approved proposals.")
    return 0


@app.callback(invoke_without_command=True)
def _cmd_status(
    ctx: typer.Context,
    *,
    root: Annotated[Path, typer.Option("--root", help="Repository root directory.")] = REPO_ROOT,
    repo: Annotated[str, typer.Option("--repo", help="GitLab repo slug.")] = GITLAB_REPO,
) -> None:
    """Show AGENTS.md files, CodeGraph index stats, and queued GitLab proposals."""
    if ctx.invoked_subcommand is not None:
        return
    rc = status(root=root, repo=repo)
    if rc != 0:
        raise typer.Exit(rc)


@app.command(name="propose")
def propose(
    *,
    target: Annotated[
        str, typer.Option("--target", help="Target AGENTS.md path (e.g. python/pgdorm/AGENTS.md).")
    ],
    title: Annotated[str, typer.Option("--title", help="Short proposal summary.")],
    friction: Annotated[
        str, typer.Option("--friction", help="Concrete friction observed (include file:line).")
    ],
    proposal: Annotated[str, typer.Option("--proposal", help="Proposed 1-2 line edit.")],
    repo: Annotated[str, typer.Option("--repo", help="GitLab repo slug.")] = GITLAB_REPO,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print the issue payload without creating it.")
    ] = False,
) -> None:
    """File a structured `agents-md` proposal issue on GitLab for `/grill-me` review."""
    full_title = f"AGENTS.md ({target}): {title}"
    body = format_proposal_body(target=target, friction=friction, proposal=proposal)
    if dry_run:
        print(f"Title: {full_title}\nLabel: {AGENTS_LABEL}\n\n{body}")
        return
    proc = subprocess.run(
        [
            "glab",
            "issue",
            "create",
            "--repo",
            repo,
            "--label",
            AGENTS_LABEL,
            "--title",
            full_title,
            "--description",
            body,
            "--yes",
        ],
        check=False,
    )
    if proc.returncode != 0:
        raise typer.Exit(proc.returncode)


def main(argv: Sequence[str] | None = None) -> int:
    cmd = typer.main.get_command(app)
    try:
        cmd.main(
            args=list(argv) if argv is not None else None,
            prog_name=app.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

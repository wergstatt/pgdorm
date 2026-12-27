"""First-class `pgdorm-codegraph test` selective runner (live PG + `<80ms` offline cache)."""

import asyncio
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from pgdorm.codegraph._cli._diff_parse import collect_diff_result
from pgdorm.codegraph._query import (
    TestSelectionResult,
    WorkspaceScope,
    ensure_fresh_sync,
    find_affected,
    is_integration_test_path,
    is_unit_test_path,
    select_tests_offline,
)
from pgdorm.codegraph._schema import ENV_DSN_VAR
from pgdorm.runtime import Pool, PoolConfig

_VALID_TIERS: frozenset[str] = frozenset({"unit", "integration", "docs", "all"})


@dataclass(frozen=True, kw_only=True, slots=True)
class TestCmdOptions:
    """Typed options for `pgdorm-codegraph test` selective test execution."""

    dsn: str | None = None
    files: tuple[str, ...] = ()
    rev: str | None = None
    from_rev: str | None = None
    to_rev: str | None = None
    stack: bool = False
    tier: str = "all"
    node_ids: bool = False
    dry_run: bool = False
    as_json: bool = False
    max_depth: int = 4
    no_sync: bool = False


def _resolve_optional_dsn(explicit_dsn: str | None) -> str:
    if explicit_dsn is not None and explicit_dsn.strip():
        return explicit_dsn.strip()
    return os.environ.get(ENV_DSN_VAR, "").strip()


async def _try_live_selection(
    dsn: str,
    root: Path,
    specs: Sequence[str],
    *,
    scope: WorkspaceScope,
    max_depth: int,
    diff_range: str,
    auto_sync: bool,
) -> TestSelectionResult | None:
    try:
        pool = await asyncio.wait_for(
            Pool.connect(dsn, max_size=2, config=PoolConfig(acquire_timeout=0.5)),
            timeout=1.0,
        )
    except Exception:  # noqa: BLE001
        return None
    try:
        async with pool:
            if auto_sync:
                await ensure_fresh_sync(pool, root, scope=scope)
            aff = await find_affected(
                pool,
                specs,
                repo_key=scope.repo_key,
                workspace=scope.workspace,
                max_depth=max_depth,
                diff_range=diff_range,
            )
    except Exception:  # noqa: BLE001
        return None
    return TestSelectionResult(
        changed_files=aff.changed_files,
        seed_symbols=tuple(s.name for s in aff.changed_symbols),
        python_files=aff.python_files,
        unit_tests=aff.unit_tests,
        integration_tests=aff.integration_tests,
        docs_tests=aff.docs_tests,
        test_node_ids=aff.test_node_ids,
        diff_range=aff.diff_range,
        source="live",
    )


def _targets_for_files(
    files: Sequence[str],
    node_ids: Sequence[str],
    *,
    use_node_ids: bool,
    predicate: Callable[[str], bool],
) -> list[str]:
    if not use_node_ids:
        return list(files)
    by_file: dict[str, list[str]] = {}
    for nid in node_ids:
        fp = nid.split("::", maxsplit=1)[0]
        if predicate(fp):
            by_file.setdefault(fp, []).append(nid)
    out: list[str] = []
    for fp in files:
        if fp in by_file:
            out.extend(by_file[fp])
        else:
            out.append(fp)
    return out


def build_tier_targets(
    sel: TestSelectionResult,
    *,
    tier: str,
    use_node_ids: bool,
) -> tuple[list[str], list[str]]:
    plain_targets: list[str] = []
    docs_targets: list[str] = []
    if tier in ("unit", "all"):
        plain_targets.extend(
            _targets_for_files(
                sel.unit_tests,
                sel.test_node_ids,
                use_node_ids=use_node_ids,
                predicate=is_unit_test_path,
            )
        )
    if tier in ("integration", "all"):
        plain_targets.extend(
            _targets_for_files(
                sel.integration_tests,
                sel.test_node_ids,
                use_node_ids=use_node_ids,
                predicate=is_integration_test_path,
            )
        )
    if tier in ("docs", "all"):
        docs_targets.extend(sel.docs_tests)
    return plain_targets, docs_targets


def build_pytest_commands(
    plain_targets: Sequence[str],
    docs_targets: Sequence[str],
    *,
    python_exe: str | None = None,
) -> list[list[str]]:
    py = python_exe or sys.executable
    cmds: list[list[str]] = []
    plain_docs = [t for t in docs_targets if " -k " not in t]
    filtered_docs = [t for t in docs_targets if " -k " in t]
    combined = [*plain_targets, *plain_docs]
    if combined:
        cmds.append([py, "-m", "pytest", "-q", *combined])
    for item in filtered_docs:
        cmds.append([py, "-m", "pytest", "-q", *shlex.split(item)])
    return cmds


def _default_pytest_runner(argv: Sequence[str], *, cwd: Path, capture: bool) -> int:
    proc = subprocess.run(  # noqa: S603
        list(argv),
        cwd=cwd,
        capture_output=capture,
        text=True,
        check=False,
    )
    return int(proc.returncode)


def _format_text_summary(
    sel: TestSelectionResult,
    *,
    tier: str,
    all_targets: Sequence[str],
    cmds: Sequence[Sequence[str]],
) -> str:
    lines: list[str] = []
    if sel.diff_range:
        lines.append(f"[diff: {sel.diff_range}]")
    lines.append(
        f"# Selective Test Plan (source={sel.source}, tier={tier}, "
        f"changed={len(sel.changed_files)}, selected={len(all_targets)})"
    )
    if not all_targets:
        lines.append("(no impacted tests found)")
        return "\n".join(lines)
    for target in all_targets:
        lines.append(f"- {target}")
    lines.append("\n## Commands")
    for argv in cmds:
        lines.append(f"- `{' '.join(argv)}`")
    return "\n".join(lines)


async def run_test_command(
    cmd: TestCmdOptions,
    *,
    scope: WorkspaceScope,
    root: Path,
    out: TextIO,
    diff_runner: Callable[..., str] | None = None,
    pytest_runner: Callable[..., int] | None = None,
    cache_path: Path | None = None,
) -> int:
    if cmd.tier not in _VALID_TIERS:
        raise ValueError(f"Invalid --tier {cmd.tier!r}; expected one of {sorted(_VALID_TIERS)}")
    if cmd.files:
        specs: tuple[str, ...] = cmd.files
        diff_range = ""
    else:
        diff_res = collect_diff_result(
            root,
            rev=cmd.rev,
            from_rev=cmd.from_rev,
            to_rev=cmd.to_rev,
            stack=cmd.stack,
            runner=diff_runner,
        )
        specs = diff_res.spans
        diff_range = diff_res.diff_range

    dsn = _resolve_optional_dsn(cmd.dsn)
    sel: TestSelectionResult | None = None
    if dsn:
        sel = await _try_live_selection(
            dsn,
            root,
            specs,
            scope=scope,
            max_depth=cmd.max_depth,
            diff_range=diff_range,
            auto_sync=not cmd.no_sync,
        )
    if sel is None:
        sel = select_tests_offline(
            root,
            files=specs,
            max_depth=cmd.max_depth,
            diff_range=diff_range,
            cache_path=cache_path,
        )

    plain_targets, docs_targets = build_tier_targets(sel, tier=cmd.tier, use_node_ids=cmd.node_ids)
    all_targets = [*plain_targets, *docs_targets]
    cmds = build_pytest_commands(plain_targets, docs_targets)
    rc = 0
    if not cmd.dry_run and cmds:
        exec_pytest = pytest_runner or _default_pytest_runner
        for argv in cmds:
            rc = exec_pytest(argv, cwd=root, capture=cmd.as_json)
            if rc != 0:
                break

    if cmd.as_json:
        payload = {
            "diff_range": sel.diff_range,
            "source": sel.source,
            "tier": cmd.tier,
            "dry_run": cmd.dry_run,
            "changed_files": list(sel.changed_files),
            "seed_symbols": list(sel.seed_symbols),
            "unit_tests": list(sel.unit_tests),
            "integration_tests": list(sel.integration_tests),
            "docs_tests": list(sel.docs_tests),
            "test_node_ids": list(sel.test_node_ids),
            "targets": all_targets,
            "commands": [list(c) for c in cmds],
            "returncode": rc,
        }
        out.write(json.dumps(payload, indent=2) + "\n")
    else:
        out.write(
            _format_text_summary(sel, tier=cmd.tier, all_targets=all_targets, cmds=cmds) + "\n"
        )
    return rc

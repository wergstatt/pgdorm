"""Pure VCS churn and SQL coverage telemetry payload parsers."""

import json
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

_JJ_RENAME_RE = re.compile(r"\{[^{}]*=>\s*([^{}]*)\}")


def detect_vcs_churn_command(root: Path, *, days: int = 90) -> list[str]:
    if (Path(root) / ".jj").exists():
        return [
            "jj",
            "--no-pager",
            "log",
            "--no-graph",
            "-T",
            'diff.summary() ++ "\\n"',
            "-n",
            "200",
        ]
    return ["git", "log", f"--since={days}.days", "--name-only", "--pretty=format:"]


def normalize_churn_path(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def parse_churn_output(output: str, *, is_jj: bool) -> dict[str, int]:
    counts: dict[str, int] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if is_jj:
            parts = line.split(maxsplit=1)
            if len(parts) != 2 or parts[0] not in ("M", "A", "D", "R", "C"):
                continue
            path_part = _JJ_RENAME_RE.sub(lambda m: m.group(1).strip(), parts[1])
            norm = normalize_churn_path(path_part)
        else:
            norm = normalize_churn_path(line)
        if norm:
            counts[norm] = counts.get(norm, 0) + 1
    return counts


def collect_vcs_churn(root: Path, *, days: int = 90) -> dict[str, int]:
    resolved = Path(root).resolve()
    cmd = detect_vcs_churn_command(resolved, days=days)
    is_jj = cmd[0] == "jj"
    exe = shutil.which(cmd[0])
    if exe is None:
        return {}
    try:
        proc = subprocess.run(  # noqa: S603
            [exe, *cmd[1:]],
            cwd=resolved,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return {}
    return parse_churn_output(proc.stdout, is_jj=is_jj) if proc.returncode == 0 else {}


def load_sql_coverage_payload(
    source: Path | str | Mapping[str, object],
) -> Mapping[str, object]:
    if isinstance(source, Mapping):
        return source
    path = Path(source)
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to load SQL coverage JSON from {path}: {exc}") from exc
    if not isinstance(loaded, Mapping):
        raise TypeError(
            f"Expected JSON object in SQL coverage payload, got {type(loaded).__name__}"
        )
    return loaded


def extract_branch_counts(entry: Mapping[str, object]) -> tuple[int, int, int]:
    total_raw = entry.get("total_count")
    cov_raw = entry.get("covered_count")
    if (
        isinstance(total_raw, int)
        and not isinstance(total_raw, bool)
        and isinstance(cov_raw, int)
        and not isinstance(cov_raw, bool)
    ):
        total = max(0, total_raw)
        covered = max(0, min(total, cov_raw))
        return total, covered, total - covered
    branches = entry.get("branches")
    total = len(branches) if isinstance(branches, Sequence) and not isinstance(branches, str) else 0
    mask_hex = entry.get("hit_mask_hex")
    covered = 0
    if isinstance(mask_hex, str) and mask_hex.strip():
        try:
            covered = int(mask_hex.strip(), 16).bit_count()
        except ValueError:
            covered = 0
    covered = min(total, covered)
    return total, covered, total - covered


def _parse_single_callsite(item: object, prefix: str) -> tuple[str, int] | None:
    if not isinstance(item, Mapping):
        return None
    raw_file = item.get("file")
    raw_line = item.get("line")
    if not isinstance(raw_file, str) or not raw_file.strip():
        return None
    if not isinstance(raw_line, int) or isinstance(raw_line, bool):
        return None
    norm = raw_file.replace("\\", "/")
    if prefix and norm.startswith(prefix):
        norm = norm[len(prefix) :]
    norm = normalize_churn_path(norm)
    return (norm, raw_line) if norm else None


def extract_callsites(entry: Mapping[str, object], root_str: str) -> list[tuple[str, int]]:
    raw_sites = entry.get("callsites")
    if not isinstance(raw_sites, Sequence) or isinstance(raw_sites, (str, bytes)):
        return []
    prefix = root_str.rstrip("/") + "/" if root_str else ""
    return [hit for item in raw_sites if (hit := _parse_single_callsite(item, prefix)) is not None]


def find_enclosing_symbol(spans: Sequence[tuple[int, int, str]], line: int) -> str | None:
    best_key: str | None = None
    best_len = 10**9
    for start, end, sym_key in spans:
        if start <= line <= end and (end - start) < best_len:
            best_len = end - start
            best_key = sym_key
    return best_key


def camel_to_snake(name: str) -> str:
    out: list[str] = []
    for idx, ch in enumerate(name):
        if (
            ch.isupper()
            and idx > 0
            and (name[idx - 1].islower() or (idx + 1 < len(name) and name[idx + 1].islower()))
        ):
            out.append("_")
        out.append(ch.lower())
    return "".join(out)

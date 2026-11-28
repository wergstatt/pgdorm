import re
import subprocess
from collections import Counter
from dataclasses import dataclass

from archmap.metrics import file_complexity, module_sizes
from archmap.paths import REPO_ROOT

_BRACE_RE = re.compile(r"^(?P<pre>.*)\{(?P<old>.*) => (?P<new>.*)\}(?P<post>.*)$")
_SEP = "@@commit@@"


@dataclass(frozen=True, kw_only=True, slots=True)
class Hotspot:
    path: str
    revisions: int
    lines: int
    complexity: int | None

    @property
    def score(self) -> int:
        # Tornhill's hotspot: change frequency x a complexity proxy (cognitive score, else lines).
        return self.revisions * (self.complexity if self.complexity is not None else self.lines)


def _rename(spec: str) -> tuple[str, str]:
    if m := _BRACE_RE.match(spec):
        old = f"{m['pre']}{m['old']}{m['post']}".replace("//", "/")
        new = f"{m['pre']}{m['new']}{m['post']}".replace("//", "/")
        return old, new
    old, _, new = spec.partition(" => ")
    return old, new


def revisions(revset: str = "::@- ~ root()") -> Counter[str]:
    """Commits touching each *current* path, following renames back through history."""
    out = subprocess.run(
        ["jj", "log", "-r", revset, "--no-graph", "-T", f'"{_SEP}\\n"', "--summary"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    alias: dict[str, str] = {}  # historical path -> path at the tip
    counts: Counter[str] = Counter()
    for commit in out.split(_SEP)[1:]:  # newest first
        for line in commit.strip().splitlines():
            status, _, spec = line.partition(" ")
            if status == "R":
                old, new = _rename(spec)
                tip = alias.get(new, new)
                counts[tip] += 1
                alias[old] = tip
            elif status in ("M", "A", "C"):
                counts[alias.get(spec, spec)] += 1
    return counts


def hotspots(limit: int = 15) -> list[Hotspot]:
    sizes, cc, revs = module_sizes(), file_complexity(), revisions()
    spots = [
        Hotspot(
            path=p,
            revisions=revs.get(p, 0),
            lines=n,
            complexity=cc.get(p, 0) if p.endswith(".py") else None,
        )
        for p, n in sizes.items()
    ]
    return sorted(spots, key=lambda h: (-h.score, h.path))[:limit]

"""Proving Grounds helpers shared by the case-study renderers."""

import re
from functools import cache

from docsgen.paths import EXAMPLES_DIR, REPO_ROOT

PROVING_TESTS = REPO_ROOT / "tests" / "proving"
PROVING_EXAMPLES = EXAMPLES_DIR / "proving"
_SNIPPET_RE = re.compile(
    r"^# --8<-- \[start:(?P<name>\w+)\]\n(?P<body>.*?)^# --8<-- \[end:(?P=name)\]",
    re.DOTALL | re.MULTILINE,
)


@cache
def snippets(source: str) -> dict[str, str]:
    """Every `# --8<-- [start:x]` region across a source's solution modules."""
    out: dict[str, str] = {}
    for path in sorted((PROVING_EXAMPLES / source).glob("*.py")):
        text = path.read_text(encoding="utf-8")
        out |= {m["name"]: m["body"].rstrip() for m in _SNIPPET_RE.finditer(text)}
    return out


RENDERERS: dict[str, object] = {}

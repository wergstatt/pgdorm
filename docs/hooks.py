import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
if str(EXAMPLES_DIR) not in sys.path:
    sys.path.insert(0, str(EXAMPLES_DIR))

from _tools import (  # noqa: E402
    DIRECTIVE_RE,
    count_lines,
    extract_symbol_source,
    find_example_by_slug,
)

_SCHEMA_PATH = EXAMPLES_DIR / "schema.py"


def _render_code(arg: str) -> str:
    slug, _, sym = arg.partition("#")
    ex_path = find_example_by_slug(slug.strip())
    if sym:
        symbol = sym.strip()
        body = extract_symbol_source(ex_path, symbol)
        title = f"examples/{ex_path.name} · {symbol}"
    else:
        body = ex_path.read_text(encoding="utf-8").rstrip()
        loc = count_lines(ex_path)
        title = f"examples/{ex_path.name} ({loc} lines)"
    return f'```python title="{title}"\n{body}\n```'


def _render_schema(arg: str) -> str:
    symbols = [s.strip() for s in arg.split(",") if s.strip()]
    blocks = [extract_symbol_source(_SCHEMA_PATH, sym) for sym in symbols]
    title = f"examples/schema.py · {', '.join(symbols)}"
    body = "\n\n\n".join(blocks)
    return f'```python title="{title}"\n{body}\n```'


def _render_erd(arg: str, page_src_path: str) -> str:
    depth = len(Path(page_src_path).parts) - 1
    prefix = "../" * depth
    return f"![The Elephant Dormitory ERD ({arg})]({prefix}assets/schema_{arg}.svg)"


def on_page_markdown(markdown: str, *, page: Any, config: Any, files: Any) -> str:
    """Expand {{code: ...}}, {{schema: ...}}, and {{erd: ...}} directives verbatim at build time."""
    _ = (config, files)
    src_path = str(page.file.src_path)

    def _replace(match: re.Match[str]) -> str:
        kind, arg = match.group(1), match.group(2).strip()
        if kind == "code":
            return _render_code(arg)
        if kind == "schema":
            return _render_schema(arg)
        if kind == "erd":
            return _render_erd(arg, src_path)
        return match.group(0)

    return DIRECTIVE_RE.sub(_replace, markdown)

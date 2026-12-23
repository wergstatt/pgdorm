import hashlib
import re
import shutil
import subprocess
from html import escape
from pathlib import Path

_STAMP_RE = re.compile(r"<!-- archmap source sha256=(?P<digest>[0-9a-f]{64}) -->")
_ROOT_RE = re.compile(r"<svg\b[^>]*>", re.DOTALL)
_VIEWBOX_RE = re.compile(r'viewBox="(?P<box>[^"]+)"')

# Graphviz emits presentation attributes; these rules override them with the site's theme
# variables (dark mode re-skins inlined diagrams) and keep light fallbacks for <img> renders.
_FONT_MONO = '"JetBrains Mono",ui-monospace,Menlo,monospace'
_FONT_SANS = '"Source Sans 3",system-ui,-apple-system,"Segoe UI",sans-serif'
_LIGHT = {
    "bg": "#fffdf8",
    "panel": "#efe9dc",
    "ink": "#1e1915",
    "muted": "#61564c",
    "line": "#d4cab8",
    "primary": "#1e508c",
    "ok": "#146352",
    "rust": "#9a4319",
    "bad": "#a62d42",
    "violet": "#7b4b94",
    "amber": "#b37412",
    "pg": "#245c96",
    "tint-violet": "#f3edf8",
    "tint-amber": "#fbf1d9",
    "tint-ok": "#e3f2ed",
    "tint-primary": "#e6eef8",
    "tint-surface": "#f5f0e6",
    "tint-rust": "#f9ece3",
    "tint-pg": "#e8f0f9",
}
_DARK = {
    "bg": "#1f1b18",
    "panel": "#28231f",
    "ink": "#f5efe4",
    "muted": "#a69b8d",
    "line": "#3a332d",
    "primary": "#7eb2e6",
    "ok": "#56c4a8",
    "rust": "#eb9b60",
    "bad": "#ee8898",
    "violet": "#c29be0",
    "amber": "#e5b24c",
    "pg": "#7eb2e6",
    "tint-violet": "#292030",
    "tint-amber": "#2e2518",
    "tint-ok": "#172b25",
    "tint-primary": "#1a2636",
    "tint-surface": "#231e1a",
    "tint-rust": "#2e2018",
    "tint-pg": "#1a2636",
}


def _v(name: str) -> str:
    return f"var(--dorm-d-{name},{_LIGHT[name]})"


_RULES = {
    ">polygon": f"fill:{_v('bg')};stroke:none",
    " text": f"font-family:{_FONT_MONO};fill:{_v('ink')}",
    " .cluster path": f"fill:{_v('tint-surface')};stroke:{_v('line')};stroke-width:1.15",
    " .cluster>text": f"font-family:{_FONT_SANS};font-weight:650;fill:{_v('muted')}",
    " .c-codegraph path": f"fill:{_v('tint-violet')};stroke:{_v('violet')};stroke-opacity:0.45",
    " .c-codegraph>text": f"fill:{_v('violet')}",
    " .c-testing path": f"fill:{_v('tint-amber')};stroke:{_v('amber')};stroke-opacity:0.45",
    " .c-testing>text": f"fill:{_v('amber')}",
    " .c-facades path": f"fill:{_v('tint-surface')};stroke:{_v('line')};stroke-width:1.2",
    " .c-migrate path": f"fill:{_v('tint-ok')};stroke:{_v('ok')};stroke-opacity:0.45",
    " .c-migrate>text": f"fill:{_v('ok')}",
    " .c-runtime path": f"fill:{_v('tint-primary')};stroke:{_v('primary')};stroke-opacity:0.42",
    " .c-runtime>text": f"fill:{_v('primary')}",
    " .c-query path": f"fill:{_v('tint-primary')};stroke:{_v('primary')};stroke-opacity:0.42",
    " .c-query>text": f"fill:{_v('primary')}",
    " .c-model path": f"fill:{_v('tint-primary')};stroke:{_v('primary')};stroke-opacity:0.42",
    " .c-model>text": f"fill:{_v('primary')}",
    " .c-foundation path": f"fill:{_v('tint-rust')};stroke:{_v('rust')};stroke-opacity:0.45",
    " .c-foundation>text": f"fill:{_v('rust')}",
    " .c-rust path": f"fill:{_v('tint-rust')};stroke:{_v('rust')};stroke-opacity:0.42",
    " .c-rust>text": f"fill:{_v('rust')}",
    " .c-ffi path": (
        f"fill:{_v('tint-amber')};stroke:{_v('amber')};stroke-width:1.3;stroke-dasharray:4 2"
    ),
    " .c-ffi>text": f"fill:{_v('amber')}",
    " .c-pg path": f"fill:{_v('tint-pg')};stroke:{_v('pg')};stroke-opacity:0.5",
    " .c-pg>text": f"fill:{_v('pg')}",
    " .c-sub path": f"fill:{_v('bg')};fill-opacity:0.55;stroke:{_v('line')};stroke-width:0.9",
    " .node path": f"fill:{_v('bg')};stroke:{_v('muted')};stroke-width:1.1",
    " .k-core path": f"stroke:{_v('primary')};stroke-width:1.45",
    " .k-migrate path": f"stroke:{_v('ok')};stroke-width:1.45",
    " .k-codegraph path": f"stroke:{_v('violet')};stroke-width:1.45",
    " .k-testing path": f"stroke:{_v('amber')};stroke-width:1.45",
    " .k-surface path": f"stroke:{_v('ink')};stroke-width:1.3",
    " .k-rust path": f"stroke:{_v('rust')};stroke-width:1.55",
    " .k-ffi path": f"fill:{_v('tint-amber')};stroke:{_v('amber')};stroke-width:1.8",
    " .k-ffi text": "font-weight:700",
    " .k-pg path": f"fill:{_v('tint-pg')};stroke:{_v('pg')};stroke-width:1.8",
    " .k-pg text": f"font-weight:700;fill:{_v('pg')}",
    " .k-facade path": f"fill:{_v('panel')};stroke:{_v('primary')};stroke-width:1.9",
    " .k-facade text": "font-weight:700",
    " .k-mod path": f"fill:{_v('panel')};stroke:{_v('muted')};stroke-width:1.0",
    " .k-ext path": f"fill:{_v('bg')};stroke-dasharray:3 2",
    " .k-ext text": f"fill:{_v('muted')}",
    " .edge path": f"stroke:{_v('muted')};stroke-opacity:0.78",
    " .edge polygon": f"fill:{_v('muted')};stroke:{_v('muted')}",
    " .edge text": f"font-family:{_FONT_SANS};fill:{_v('muted')};font-size:9.5px",
    " .e-lazy path": "stroke-dasharray:4 3",
    " .e-ffi path": f"stroke:{_v('amber')};stroke-opacity:0.95",
    " .e-ffi polygon": f"fill:{_v('amber')};stroke:{_v('amber')}",
    " .e-ffi text": f"fill:{_v('amber')};font-weight:650",
    " .e-wire path": f"stroke:{_v('pg')};stroke-opacity:0.95",
    " .e-wire polygon": f"fill:{_v('pg')};stroke:{_v('pg')}",
    " .e-wire text": f"fill:{_v('pg')};font-weight:650",
    " .e-ext path": f"stroke:{_v('line')};stroke-dasharray:2 3",
    " .e-ext polygon": f"fill:{_v('line')};stroke:{_v('line')}",
}
_DARK_DECLS = ";".join(f"--dorm-d-{k}:{v}" for k, v in _DARK.items())
CSS = (
    "\n".join(f".archmap{sel}{{{decl}}}" for sel, decl in _RULES.items())
    + f"\n@media (prefers-color-scheme: dark){{svg{{{_DARK_DECLS}}}}}"
)


RENDERER_REV = "2"  # bump when `render` post-processing changes


def digest(dot_text: str) -> str:
    """Fingerprint of everything that shapes an SVG, so `check` needs no Graphviz."""
    payload = f"{RENDERER_REV}\x00{CSS}\x00{dot_text}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def graphviz_available() -> bool:
    return shutil.which("dot") is not None and shutil.which("tred") is not None


def _run(cmd: list[str], stdin: str) -> str:
    proc = subprocess.run(cmd, input=stdin, check=True, capture_output=True, text=True)
    if "Error" in proc.stderr or not proc.stdout:  # Graphviz exits 0 on syntax errors
        raise RuntimeError(f"{cmd[0]} failed: {proc.stderr.strip()}")
    return proc.stdout


def render(dot_text: str, *, title: str) -> str:
    """Transitive reduction (`tred`) + `dot` layout, re-skinned for the docs theme."""
    raw = _run(["dot", "-Tsvg"], _run(["tred"], dot_text))
    body = raw[raw.index("<svg") :]
    root = _ROOT_RE.search(body)
    assert root is not None
    box = _VIEWBOX_RE.search(root.group(0))
    assert box is not None
    body = body[root.end() :]
    body = re.sub(r"<!--.*?-->\n?", "", body, flags=re.DOTALL)
    body = re.sub(r'\sid="[^"]*"', "", body)
    body = body.replace('class="graph"', 'class="graph archmap"', 1)
    # Graphviz sizes in points; cap inlined (width: 100%) diagrams at their natural pixel size.
    width = round(float(box["box"].split()[2]) * 4 / 3)
    xlink = ' xmlns:xlink="http://www.w3.org/1999/xlink"' if "xlink:" in body else ""
    head = (
        f"<!-- archmap source sha256={digest(dot_text)} -->\n"
        f'<svg xmlns="http://www.w3.org/2000/svg"{xlink} viewBox="{box["box"]}" role="img" '
        f'aria-label="{escape(title)}" style="max-width:{width}px;margin-inline:auto">'
        f"\n<style>\n{CSS}\n</style>"
    )
    return head + body


def stamp_text(text: str) -> str | None:
    m = _STAMP_RE.search(text[:200])
    return m["digest"] if m else None


def stamp(path: Path) -> str | None:
    if not path.is_file():
        return None
    return stamp_text(path.read_text(encoding="utf-8")[:200])

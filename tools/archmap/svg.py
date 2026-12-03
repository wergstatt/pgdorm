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
_FONT_SANS = 'Geist,system-ui,-apple-system,"Segoe UI",sans-serif'
_LIGHT = {
    "bg": "#ffffff",
    "panel": "#f4f2ec",
    "ink": "#10131f",
    "muted": "#5d6579",
    "line": "#c9c4b8",
    "primary": "#3b4bdb",
    "ok": "#0c8f78",
    "rust": "#c2410c",
    "bad": "#d4493f",
}
_DARK = {
    "bg": "#121726",
    "panel": "#171d2f",
    "ink": "#f3f4f8",
    "muted": "#8e96ab",
    "line": "#252c41",
    "primary": "#8c98ff",
    "ok": "#3dd6b5",
    "rust": "#ff9a62",
    "bad": "#ff8ba0",
}


def _v(name: str) -> str:
    return f"var(--dorm-d-{name},{_LIGHT[name]})"


def _tint(name: str, pct: int) -> str:
    return f"color-mix(in srgb,{_v(name)} {pct}%,{_v('panel')})"


_RULES = {
    ">polygon": f"fill:{_v('bg')};stroke:none",
    " text": f"font-family:{_FONT_MONO};fill:{_v('ink')}",
    " .cluster path": f"fill:none;stroke:{_v('line')};stroke-width:1.2",
    " .cluster>text": f"font-family:{_FONT_SANS};font-weight:650;fill:{_v('muted')}",
    " .node path": f"fill:{_v('panel')};stroke:{_v('muted')}",
    " .k-core path": f"stroke:{_v('primary')};stroke-width:1.6",
    " .k-migrate path": f"stroke:{_v('ok')};stroke-width:1.6",
    " .k-surface path": f"stroke:{_v('ink')}",
    " .k-rust path": f"stroke:{_v('rust')};stroke-width:1.6",
    " .k-facade path": f"stroke:{_v('primary')};stroke-width:1.8",
    " .k-facade text": "font-weight:700",
    " .k-ext path": f"fill:{_v('bg')};stroke-dasharray:3 2",
    " .k-ext text": f"fill:{_v('muted')}",
    " .sz-big path": f"fill:{_tint('rust', 18)};stroke:{_v('rust')}",
    " .sz-huge path": f"fill:{_tint('bad', 26)};stroke:{_v('bad')};stroke-width:2",
    " .edge path": f"stroke:{_v('muted')}",
    " .edge polygon": f"fill:{_v('muted')};stroke:{_v('muted')}",
    " .edge text": f"font-family:{_FONT_SANS};fill:{_v('muted')}",
    " .e-lazy path": "stroke-dasharray:4 3",
    " .e-ext path": f"stroke:{_v('line')};stroke-dasharray:2 3",
    " .e-ext polygon": f"fill:{_v('line')};stroke:{_v('line')}",
}
_DARK_DECLS = ";".join(f"--dorm-d-{k}:{v}" for k, v in _DARK.items())
CSS = (
    "\n".join(f".archmap{sel}{{{decl}}}" for sel, decl in _RULES.items())
    + f"\n@media (prefers-color-scheme: dark){{:root{{{_DARK_DECLS}}}}}"
)


RENDERER_REV = "1"  # bump when `render` post-processing changes


def digest(dot_text: str) -> str:
    """Fingerprint of everything that shapes an SVG, so `check` needs no Graphviz."""
    payload = "\0".join((RENDERER_REV, CSS, dot_text))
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


def stamp(path: Path) -> str | None:
    if not path.is_file():
        return None
    m = _STAMP_RE.search(path.read_text(encoding="utf-8")[:200])
    return m["digest"] if m else None

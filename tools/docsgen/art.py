"""Cast avatars as code: one template per character, expressions composed at fixed anchors."""

from dataclasses import dataclass
from pathlib import Path

from docsgen.cast import CAST, Character
from docsgen.paths import ART_DIR

INK = "#231d18"
LINE = f'stroke="{INK}" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"'
THIN = f'stroke="{INK}" stroke-width="2.4" stroke-linecap="round" fill="none"'


@dataclass(frozen=True, kw_only=True, slots=True)
class Face:
    eyes: tuple[tuple[float, float], tuple[float, float]]
    mouth: tuple[float, float] | None
    mouth_w: float = 12
    eye_r: float = 3.4
    brow_dy: float = 9
    eye_fill: str = INK
    blush: str = "#ff9aa8"


def _eye_svg(x: float, y: float, face: Face, expression: str) -> str:
    r = face.eye_r
    if expression == "happy":
        return f'<path d="M{x - r - 1} {y + 1} Q{x} {y - r - 3} {x + r + 1} {y + 1}" {THIN}/>'
    if expression == "smug":
        return (
            f'<path d="M{x - r - 1} {y} L{x + r + 1} {y}" {THIN}/>'
            f'<path d="M{x - r} {y} Q{x} {y + r + 1} {x + r} {y}" fill="{face.eye_fill}"/>'
        )
    return (
        f'<circle cx="{x}" cy="{y}" r="{r}" fill="{face.eye_fill}"/>'
        f'<circle cx="{x + r * 0.35}" cy="{y - r * 0.4}" r="{r * 0.35}" fill="#ffffff"/>'
    )


def _brow_svg(x: float, y: float, side: int, face: Face, expression: str) -> str:
    by = y - face.brow_dy
    if expression == "worried":
        return f'<path d="M{x - 5} {by + 1} L{x + 5} {by - 3}" {THIN}/>'
    if expression == "smug" and side > 0:
        return f'<path d="M{x - 5} {by} Q{x} {by - 4} {x + 5} {by - 1}" {THIN}/>'
    return ""


def _eyes(face: Face, expression: str) -> str:
    parts: list[str] = []
    for i, (x, y) in enumerate(face.eyes):
        side = -1 if i == 0 else 1
        parts.append(_eye_svg(x, y, face, expression))
        parts.append(_brow_svg(x, y, side, face, expression))
    return "".join(parts)


def _mouth(face: Face, expression: str) -> str:
    if face.mouth is None:
        return ""
    x, y = face.mouth
    w = face.mouth_w / 2
    if expression == "happy":
        x0, x1 = x - w * 0.55, x + w * 0.55
        y0, y1 = y + w * 0.55, y + w * 0.2
        return (
            f'<path d="M{x - w} {y - 1} Q{x} {y + w + 3} {x + w} {y - 1} Z" fill="{INK}"/>'
            f'<path d="M{x0} {y0} Q{x} {y1} {x1} {y0}" fill="#ff7b8f"/>'
        )
    if expression == "worried":
        return f'<path d="M{x - w} {y + 2} Q{x - w / 2} {y - 2} {x} {y + 1} T{x + w} {y}" {THIN}/>'
    if expression == "smug":
        return f'<path d="M{x - w} {y + 1} Q{x + w * 0.2} {y + 3} {x + w} {y - 3}" {THIN}/>'
    return f'<path d="M{x - w * 0.7} {y} Q{x} {y + 4} {x + w * 0.7} {y}" {THIN}/>'


def _extras(face: Face, expression: str) -> str:
    out = ""
    if expression == "happy" and face.blush:
        for x, y in face.eyes:
            cx = x + (-6 if x < 64 else 6)
            out += (
                f'<ellipse cx="{cx}" cy="{y + 9}" rx="4.5" ry="2.6" '
                f'fill="{face.blush}" opacity="0.7"/>'
            )
    if expression == "worried":
        x, y = face.eyes[1]
        out += (
            f'<path d="M{x + 14} {y - 10} q4 6 0 9 q-4 -3 0 -9 Z" fill="#7cc6ff" '
            f'stroke="{INK}" stroke-width="1.6"/>'
        )
    return out


# Each template draws the character bust; `{face}` is replaced by eyes, brows, mouth and extras.
TEMPLATES: dict[str, tuple[str, str, Face]] = {
    "maya": (
        "#dfe4ff",
        f"""
<path d="M18 132 C22 100 42 92 64 92 C86 92 106 100 110 132 Z" fill="#1e508c" {LINE}/>
<path d="M50 92 L64 108 L78 92" fill="none" {LINE}/>
<circle cx="64" cy="22" r="12" fill="#2b1d16" {LINE}/>
<path d="M33 60 C33 30 95 30 95 60 L96 74 C88 64 80 52 74 44 C64 52 48 56 34 74 Z"
      fill="#2b1d16" {LINE}/>
<ellipse cx="64" cy="62" rx="27" ry="30" fill="#c68a62" {LINE}/>
<path d="M37 56 C42 38 82 34 92 54 C80 50 66 44 60 38 C54 46 44 52 37 56 Z" fill="#2b1d16" {LINE}/>
<circle cx="52" cy="62" r="9" fill="rgba(255,255,255,0.35)" {LINE}/>
<circle cx="76" cy="62" r="9" fill="rgba(255,255,255,0.35)" {LINE}/>
<path d="M61 62 L67 62" {THIN}/>
<path d="M36 68 C30 68 30 80 38 80" fill="none" {LINE}/>
<rect x="30" y="74" width="9" height="12" rx="4" fill="#c88a1e" {LINE}/>
""",
        Face(eyes=((52, 62), (76, 62)), mouth=(64, 78), mouth_w=13, eye_r=3.1, brow_dy=14),
    ),
    "jumbo": (
        "#ffe9b8",
        f"""
<ellipse cx="28" cy="62" rx="24" ry="31" fill="#8a93a7" {LINE}/>
<ellipse cx="100" cy="62" rx="24" ry="31" fill="#8a93a7" {LINE}/>
<ellipse cx="29" cy="63" rx="13" ry="19" fill="#d9a3b3"/>
<ellipse cx="99" cy="63" rx="13" ry="19" fill="#d9a3b3"/>
<ellipse cx="64" cy="58" rx="29" ry="31" fill="#9ba4b7" {LINE}/>
<path d="M54 74 C50 96 58 112 74 120 L84 112 C70 104 70 92 74 74 Z" fill="#9ba4b7" {LINE}/>
<path d="M58 92 L68 92 M57 100 L69 101" {THIN} opacity="0.5"/>
<path d="M46 80 C42 88 44 94 49 96" fill="#fffdf6" {LINE}/>
<path d="M82 80 C86 88 84 94 79 96" fill="#fffdf6" {LINE}/>
<path d="M44 32 C44 12 84 12 84 32 Z" fill="#2d3348" {LINE}/>
<path d="M45 27 L83 27" stroke="#d98e1a" stroke-width="4"/>
<ellipse cx="64" cy="32" rx="27" ry="5.5" fill="#2d3348" {LINE}/>
""",
        Face(eyes=((52, 52), (76, 52)), mouth=None, eye_r=3.4, brow_dy=9),
    ),
    "bram": (
        "#dcefff",
        f"""
<path d="M22 70 C18 40 40 18 64 18 C88 18 110 40 106 70 C110 90 96 104 64 104 C32 104 18 90 22 70 Z"
      fill="#7b4a2e" {LINE}/>
<path d="M34 34 L40 24 L46 32 L54 20 L60 30 L68 18 L74 30 L82 20 L88 32 L94 26 L96 40"
      fill="#5e3620" {LINE}/>
<ellipse cx="64" cy="62" rx="26" ry="28" fill="#9a6442" {LINE}/>
<path d="M56 76 C52 96 58 110 72 118 L82 110 C70 102 70 92 72 76 Z" fill="#9a6442" {LINE}/>
<path d="M44 80 C30 92 30 110 46 116 C40 106 42 94 50 86 Z" fill="#fffdf6" {LINE}/>
<path d="M84 80 C98 92 98 110 82 116 C88 106 86 94 78 86 Z" fill="#fffdf6" {LINE}/>
""",
        Face(eyes=((53, 58), (75, 58)), mouth=None, eye_r=3.2, brow_dy=8),
    ),
    "pip": (
        "#ffe0ea",
        f"""
<ellipse cx="34" cy="66" rx="18" ry="22" fill="#a99fb6" {LINE}/>
<ellipse cx="94" cy="66" rx="18" ry="22" fill="#a99fb6" {LINE}/>
<ellipse cx="35" cy="67" rx="9" ry="13" fill="#f4b6c6"/>
<ellipse cx="93" cy="67" rx="9" ry="13" fill="#f4b6c6"/>
<ellipse cx="64" cy="64" rx="25" ry="26" fill="#b8aec6" {LINE}/>
<path d="M57 78 C54 94 60 106 72 110 L78 102 C68 98 68 90 70 78 Z" fill="#b8aec6" {LINE}/>
<circle cx="92" cy="40" r="6" fill="#ffd447" {LINE}/>
<circle cx="84" cy="36" r="5" fill="#ff7b9c" {LINE}/>
<circle cx="98" cy="32" r="5" fill="#ff7b9c" {LINE}/>
<circle cx="96" cy="47" r="5" fill="#ff7b9c" {LINE}/>
""",
        Face(eyes=((54, 60), (74, 60)), mouth=None, eye_r=3.6, brow_dy=8),
    ),
    "management": (
        "#fff4c2",
        f"""
<g transform="rotate(-6 64 64)">
<path d="M28 26 L100 26 L100 92 L84 104 L28 104 Z" fill="#f7e092" {LINE}/>
<path d="M84 104 L84 92 L100 92" fill="#f3cd52" {LINE}/>
<path d="M40 46 L86 46 M40 60 L80 60 M40 74 L70 74" {THIN}/>
<path d="M40 88 L56 88" stroke="#e5484d" stroke-width="3" stroke-linecap="round"/>
</g>
<circle cx="64" cy="26" r="7" fill="#e5484d" {LINE}/>
""",
        Face(eyes=((0, 0), (0, 0)), mouth=None),
    ),
    "otis": (
        "#ffe3d3",
        f"""
<path d="M18 132 C22 102 42 94 64 94 C86 94 106 102 110 132 Z" fill="#394156" {LINE}/>
<path d="M50 95 L64 110 L78 95" fill="none" stroke="#d97736"
      stroke-width="4" stroke-linecap="round"/>
<circle cx="38" cy="34" r="9" fill="#8b829e" {LINE}/>
<circle cx="90" cy="34" r="9" fill="#8b829e" {LINE}/>
<circle cx="38" cy="34" r="4.5" fill="#e8a8b8"/>
<circle cx="90" cy="34" r="4.5" fill="#e8a8b8"/>
<ellipse cx="64" cy="54" rx="28" ry="24" fill="#8b829e" {LINE}/>
<path d="M38 30 L90 30" stroke="#474157" stroke-width="4" stroke-linecap="round"/>
<circle cx="53" cy="28" r="6.5" fill="#ffe49e" stroke="#c86d28" stroke-width="3"/>
<circle cx="75" cy="28" r="6.5" fill="#ffe49e" stroke="#c86d28" stroke-width="3"/>
<path d="M59.5 28 L68.5 28" stroke="#c86d28" stroke-width="3"/>
<ellipse cx="64" cy="77" rx="34" ry="21" fill="#a79eba" {LINE}/>
<ellipse cx="52" cy="69" rx="4.2" ry="2.8" fill="#4b435c" transform="rotate(-15 52 69)"/>
<ellipse cx="76" cy="69" rx="4.2" ry="2.8" fill="#4b435c" transform="rotate(15 76 69)"/>
""",
        Face(
            eyes=((49, 49), (79, 49)),
            mouth=(64, 83),
            mouth_w=17,
            eye_r=3.5,
            brow_dy=9,
            blush="#f5a3b0",
        ),
    ),
    "gerald": (
        "#e2f4da",
        f"""
<path d="M22 132 C26 106 44 98 64 98 C84 98 102 106 106 132 Z" fill="#2d3348" {LINE}/>
<path d="M51 98 L64 114 L77 98" fill="#ffffff" {LINE}/>
<path d="M59 102 L64 124 L69 102 Z" fill="#e5484d" {LINE}/>
<path d="M52 80 L50 104 L78 104 L76 80 Z" fill="#f4b942" {LINE}/>
<circle cx="58" cy="96" r="3.4" fill="#9a5526"/>
<circle cx="71" cy="100" r="2.8" fill="#9a5526"/>
<path d="M51 34 L47 16 M77 34 L81 16" {LINE}/>
<circle cx="46" cy="15" r="5" fill="#7c4724" {LINE}/>
<circle cx="82" cy="15" r="5" fill="#7c4724" {LINE}/>
<path d="M42 42 C30 34 22 38 24 46 C26 52 36 52 44 48 Z" fill="#f4b942" {LINE}/>
<path d="M86 42 C98 34 106 38 104 46 C102 52 92 52 84 48 Z" fill="#f4b942" {LINE}/>
<path d="M40 52 C40 30 88 30 88 52 L84 78 C82 90 74 94 64 94 C54 94 46 90 44 78 Z"
      fill="#f4b942" {LINE}/>
<ellipse cx="64" cy="39" rx="5.5" ry="3.8" fill="#9a5526"/>
<ellipse cx="64" cy="79" rx="18" ry="13" fill="#fde3a7" {LINE}/>
<ellipse cx="57" cy="74" rx="2.4" ry="1.6" fill="#6b3d1e" transform="rotate(-15 57 74)"/>
<ellipse cx="71" cy="74" rx="2.4" ry="1.6" fill="#6b3d1e" transform="rotate(15 71 74)"/>
""",
        Face(
            eyes=((52, 56), (76, 56)),
            mouth=(64, 83),
            mouth_w=13,
            eye_r=3.3,
            brow_dy=10,
            blush="#ff9aa8",
        ),
    ),
    "rocco": (
        "#efe4ff",
        f"""
<path d="M20 132 C22 102 42 92 64 92 C86 92 106 102 108 132 Z" fill="#1d2130" {LINE}/>
<text x="64" y="122" font-family="Arial, sans-serif" font-size="11" font-weight="700"
      fill="#ffffff" text-anchor="middle">STAFF</text>
<ellipse cx="34" cy="38" rx="8" ry="12" fill="#8e8a96" {LINE} transform="rotate(-20 34 38)"/>
<ellipse cx="94" cy="38" rx="8" ry="12" fill="#8e8a96" {LINE} transform="rotate(20 94 38)"/>
<path d="M36 54 C36 34 92 34 92 54 L96 80 C96 96 82 100 64 100 C46 100 32 96 32 80 Z"
      fill="#9c98a6" {LINE}/>
<path d="M58 78 L64 54 L72 78 Z" fill="#fffdf6" {LINE}/>
<path d="M40 58 L60 58 L58 66 C56 70 44 70 42 66 Z M68 58 L88 58 L86 66 C84 70 72 70 70 66 Z"
      fill="{INK}"/>
<path d="M60 60 L68 60" stroke="{INK}" stroke-width="3"/>
""",
        Face(
            eyes=((50, 62), (78, 62)),
            mouth=(64, 88),
            mouth_w=14,
            eye_r=0,
            brow_dy=10,
            eye_fill="#1d2130",
        ),
    ),
}


def render_avatar(c: Character, expression: str) -> str:
    bg, body, face = TEMPLATES[c.key]
    stem = f"{c.key}-{expression}"
    if c.key == "management":
        face_svg = ""
    elif c.key == "rocco":
        # Sunglasses hide the eyes; brows and mouth still emote.
        face_svg = _mouth(face, expression) + _extras(
            Face(eyes=face.eyes, mouth=None, blush=""), expression
        )
    else:
        face_svg = _eyes(face, expression) + _mouth(face, expression) + _extras(face, expression)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" role="img" '
        f'aria-label="{c.name} ({expression})">\n'
        f'<defs><clipPath id="{stem}-clip"><circle cx="64" cy="64" r="60"/></clipPath></defs>\n'
        f'<circle cx="64" cy="64" r="60" fill="{bg}"/>\n'
        f'<g clip-path="url(#{stem}-clip)">{body}{face_svg}</g>\n'
        f'<circle cx="64" cy="64" r="60" fill="none" stroke="{INK}" stroke-width="3"/>\n'
        "</svg>\n"
    )


def avatar_files() -> dict[Path, str]:
    return {
        ART_DIR / "cast" / f"{c.key}-{e}.svg": render_avatar(c, e)
        for c in CAST
        for e in c.expressions
    }

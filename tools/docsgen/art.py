"""Cast avatars as code: one template per character, expressions composed at fixed anchors."""

from dataclasses import dataclass
from pathlib import Path

from docsgen.cast import CAST, Character
from docsgen.paths import ART_DIR

INK = "#141827"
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


def _eyes(face: Face, expression: str) -> str:
    parts: list[str] = []
    for i, (x, y) in enumerate(face.eyes):
        side = -1 if i == 0 else 1
        r = face.eye_r
        if expression == "happy":
            parts.append(
                f'<path d="M{x - r - 1} {y + 1} Q{x} {y - r - 3} {x + r + 1} {y + 1}" {THIN}/>'
            )
        elif expression == "smug":
            parts.append(f'<path d="M{x - r - 1} {y} L{x + r + 1} {y}" {THIN}/>')
            parts.append(
                f'<path d="M{x - r} {y} Q{x} {y + r + 1} {x + r} {y}" fill="{face.eye_fill}"/>'
            )
        else:
            parts.append(f'<circle cx="{x}" cy="{y}" r="{r}" fill="{face.eye_fill}"/>')
            parts.append(
                f'<circle cx="{x + r * 0.35}" cy="{y - r * 0.4}" r="{r * 0.35}" fill="#ffffff"/>'
            )
        by = y - face.brow_dy
        if expression == "worried":
            inner, outer = (by - 3, by + 1) if side < 0 else (by + 1, by - 3)
            y0, y1 = (inner, outer) if side > 0 else (outer, inner)
            parts.append(f'<path d="M{x - 5} {y0} L{x + 5} {y1}" {THIN}/>')
        elif expression == "smug" and side > 0:
            parts.append(f'<path d="M{x - 5} {by} Q{x} {by - 4} {x + 5} {by - 1}" {THIN}/>')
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
<path d="M18 132 C22 100 42 92 64 92 C86 92 106 100 110 132 Z" fill="#3b4bdb" {LINE}/>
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
<rect x="30" y="74" width="9" height="12" rx="4" fill="#f59e0b" {LINE}/>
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
    "manny": (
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
<path d="M28 26 L100 26 L100 92 L84 104 L28 104 Z" fill="#ffe58a" {LINE}/>
<path d="M84 104 L84 92 L100 92" fill="#f3cd52" {LINE}/>
<path d="M40 46 L86 46 M40 60 L80 60 M40 74 L70 74" {THIN}/>
<path d="M40 88 L56 88" stroke="#e5484d" stroke-width="3" stroke-linecap="round"/>
</g>
<circle cx="64" cy="26" r="7" fill="#e5484d" {LINE}/>
""",
        Face(eyes=((0, 0), (0, 0)), mouth=None),
    ),
    "ferris": (
        "#ffe3d3",
        f"""
<path d="M30 52 L44 64 M98 52 L84 64" {LINE}/>
<path d="M18 40 C10 30 18 18 28 24 L32 32 L24 36 C22 40 24 44 30 46 Z" fill="#f2703a" {LINE}/>
<path d="M110 40 C118 30 110 18 100 24 L96 32 L104 36 C106 40 104 44 98 46 Z"
      fill="#f2703a" {LINE}/>
<path d="M30 112 L40 98 M98 112 L88 98 M40 118 L48 102 M88 118 L80 102" {LINE}/>
<ellipse cx="64" cy="82" rx="38" ry="24" fill="#f2703a" {LINE}/>
<path d="M54 58 L54 42 M74 58 L74 42" {LINE}/>
<circle cx="54" cy="38" r="9" fill="#ffffff" {LINE}/>
<circle cx="74" cy="38" r="9" fill="#ffffff" {LINE}/>
""",
        Face(
            eyes=((54, 38), (74, 38)),
            mouth=(64, 86),
            mouth_w=16,
            eye_r=3.6,
            brow_dy=13,
            blush="#ffb38a",
        ),
    ),
    "panda": (
        "#e2f4da",
        f"""
<path d="M24 132 C26 104 44 96 64 96 C84 96 102 104 104 132 Z" fill="#2d3348" {LINE}/>
<path d="M58 96 L64 120 L70 96 Z" fill="#e5484d" {LINE}/>
<circle cx="34" cy="34" r="13" fill="#1d2130" {LINE}/>
<circle cx="94" cy="34" r="13" fill="#1d2130" {LINE}/>
<ellipse cx="64" cy="62" rx="33" ry="31" fill="#ffffff" {LINE}/>
<ellipse cx="50" cy="60" rx="9" ry="11" fill="#1d2130" transform="rotate(-25 50 60)"/>
<ellipse cx="78" cy="60" rx="9" ry="11" fill="#1d2130" transform="rotate(25 78 60)"/>
<ellipse cx="64" cy="72" rx="6" ry="4" fill="#1d2130"/>
<path d="M92 80 L104 70" stroke="#5cae4c" stroke-width="5" stroke-linecap="round"/>
<path d="M100 72 l6 -6 M98 76 l8 -1" stroke="#5cae4c" stroke-width="3" stroke-linecap="round"/>
""",
        Face(
            eyes=((50, 60), (78, 60)),
            mouth=(64, 80),
            mouth_w=12,
            eye_r=3,
            brow_dy=13,
            eye_fill="#ffffff",
        ),
    ),
    "polar": (
        "#d7eeff",
        f"""
<path d="M24 132 C26 104 44 96 64 96 C84 96 102 104 104 132 Z" fill="#3b82f6" {LINE}/>
<path d="M30 98 C50 108 78 108 98 98 L96 110 C76 118 52 118 32 110 Z" fill="#e5484d" {LINE}/>
<circle cx="38" cy="34" r="11" fill="#f4f6fa" {LINE}/>
<circle cx="90" cy="34" r="11" fill="#f4f6fa" {LINE}/>
<ellipse cx="64" cy="62" rx="32" ry="31" fill="#f4f6fa" {LINE}/>
<ellipse cx="64" cy="76" rx="15" ry="11" fill="#ffffff" {LINE}/>
<ellipse cx="64" cy="71" rx="6" ry="4" fill="{INK}"/>
""",
        Face(eyes=((51, 56), (77, 56)), mouth=(64, 82), mouth_w=10, eye_r=3.2, brow_dy=9),
    ),
    "duck": (
        "#dff6f0",
        f"""
<path d="M26 132 C28 106 44 96 64 96 C84 96 100 106 102 132 Z" fill="#ffd447" {LINE}/>
<circle cx="64" cy="58" r="32" fill="#ffd447" {LINE}/>
<path d="M56 30 C58 18 70 18 72 28" fill="#ffd447" {LINE}/>
<path d="M40 74 C52 66 76 66 88 74 C80 88 48 88 40 74 Z" fill="#ff9f1c" {LINE}/>
<path d="M44 76 C56 80 72 80 84 76" {THIN}/>
<circle cx="52" cy="56" r="10" fill="rgba(255,255,255,0.4)" {LINE}/>
<circle cx="76" cy="56" r="10" fill="rgba(255,255,255,0.4)" {LINE}/>
<path d="M62 56 L66 56" {THIN}/>
<rect x="84" y="104" width="22" height="16" rx="3" fill="#ffffff" {LINE}/>
<path d="M89 110 L101 110 M89 115 L97 115" stroke="{INK}" stroke-width="2" stroke-linecap="round"/>
""",
        Face(eyes=((52, 56), (76, 56)), mouth=None, eye_r=3.2, brow_dy=14),
    ),
    "moby": (
        "#d9e8ff",
        f"""
<path d="M56 30 C50 16 40 18 40 26 M64 30 C64 14 64 12 64 12 M72 30 C78 16 88 18 88 26"
      fill="none" stroke="#4fb3ff" stroke-width="4" stroke-linecap="round"/>
<path d="M14 80 C14 50 40 34 70 34 C100 34 116 54 116 76
         C116 102 92 112 64 112 C34 112 14 104 14 80 Z"
      fill="#4c7cf0" {LINE}/>
<path d="M22 92 C40 104 88 106 110 88 C104 104 86 112 64 112 C40 112 26 106 22 92 Z"
      fill="#cfe0ff" {LINE}/>
<rect x="66" y="22" width="16" height="12" rx="2" fill="#f59e0b" {LINE}/>
<rect x="84" y="22" width="16" height="12" rx="2" fill="#f43f5e" {LINE}/>
<rect x="75" y="10" width="16" height="12" rx="2" fill="#10b981" {LINE}/>
""",
        Face(eyes=((46, 66), (80, 66)), mouth=(62, 84), mouth_w=18, eye_r=3.4, brow_dy=9),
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

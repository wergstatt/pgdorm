import html
import re
from dataclasses import dataclass

from docsgen.cast import NARRATOR, character

# A comic is a dialogue blockquote preceded by `<!-- dorm:comic scene=<name> -->`.
# On GitLab it reads as a script; the MkDocs hook turns it into a strip of panels.
COMIC_RE = re.compile(
    r"^<!-- dorm:comic(?P<arg>[^\n]*?) -->\n(?P<quote>(?:>[^\n]*(?:\n|$))+)",
    re.MULTILINE,
)
_SPEAKER_RE = re.compile(r"^\*\*(?P<label>[^*]+?):\*\*\s*(?P<text>.*)$", re.DOTALL)
_EXPR_RE = re.compile(r"\s*\((?P<expr>[a-z]+)\)\s*$")
_LEAD_SYMBOLS_RE = re.compile(r"^[^\w]+")


@dataclass(frozen=True, kw_only=True, slots=True)
class Line:
    speaker: str
    expression: str
    text: str


@dataclass(frozen=True, kw_only=True, slots=True)
class Comic:
    scene: str
    lines: tuple[Line, ...]
    start: int
    end: int


def _paragraphs(quote: str) -> list[str]:
    body = "\n".join(re.sub(r"^> ?", "", ln) for ln in quote.rstrip("\n").splitlines())
    return [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]


def parse_line(paragraph: str) -> Line:
    match = _SPEAKER_RE.match(paragraph)
    if match is None:
        return Line(speaker=NARRATOR, expression="", text=paragraph.strip("*_ ").strip())
    label = match.group("label").strip()
    expression = "neutral"
    if expr := _EXPR_RE.search(label):
        expression = expr.group("expr")
        label = label[: expr.start()]
    name = _LEAD_SYMBOLS_RE.sub("", label).strip()
    return Line(speaker=name, expression=expression, text=" ".join(match.group("text").split()))


def find_comics(text: str) -> list[Comic]:
    comics: list[Comic] = []
    for m in COMIC_RE.finditer(text):
        scene_match = re.search(r"scene=(\S+)", m.group("arg"))
        comics.append(
            Comic(
                scene=scene_match.group(1) if scene_match else "",
                lines=tuple(parse_line(p) for p in _paragraphs(m.group("quote"))),
                start=m.start(),
                end=m.end(),
            )
        )
    return comics


def problems(comic: Comic) -> list[str]:
    errors: list[str] = []
    if not comic.scene:
        errors.append("comic without scene=")
    for line in comic.lines:
        if line.speaker == NARRATOR:
            continue
        c = character(line.speaker)
        if c is None:
            errors.append(f"unknown comic speaker {line.speaker!r}")
        elif line.expression not in c.expressions:
            errors.append(f"{c.name} has no expression {line.expression!r}")
    return errors


def inline_md(text: str) -> str:
    """Tiny inline renderer for speech bubbles: code, bold, italics. Escapes everything else."""
    parts = re.split(r"(`[^`]+`)", text)
    out: list[str] = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) > 1:
            out.append(f"<code>{html.escape(part[1:-1])}</code>")
            continue
        esc = html.escape(part, quote=False)
        esc = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", esc)
        out.append(esc)
    return "".join(out)


def to_html(comic: Comic, base: str) -> str:
    """Render panels; `base` is the relative prefix from the built page to the site root."""
    scene = (
        f'<img class="dorm-comic__scene" src="{base}assets/art/scenes/{comic.scene}.svg" alt="">'
    )
    panels: list[str] = []
    caption = ""
    strip_caption = ""
    for line in comic.lines:
        if line.speaker == NARRATOR:
            caption = line.text
            if not strip_caption:
                strip_caption = line.text
            continue
        c = character(line.speaker)
        assert c is not None
        cap = f'<p class="dorm-comic__caption">{inline_md(caption)}</p>' if caption else ""
        caption = ""
        avatar_src = f"{base}assets/{c.avatar(line.expression)}"
        avatar = f'<img class="dorm-comic__avatar" src="{avatar_src}" alt="">'
        speaker_name = html.escape(c.name)
        panels.append(
            f'<div class="dorm-comic__panel dorm-comic__panel--{c.key}">{scene}{cap}'
            f'<p class="dorm-comic__bubble">'
            f'<span class="sr-only">{speaker_name}: </span>{inline_md(line.text)}</p>'
            f'<p class="dorm-comic__speaker" aria-hidden="true">'
            f"{avatar}<span>{speaker_name}</span></p></div>"
        )
    if caption:
        panels.append(
            f'<div class="dorm-comic__panel dorm-comic__panel--caption">{scene}'
            f'<p class="dorm-comic__caption">{inline_md(caption)}</p></div>'
        )
    count = len(panels)
    figcaption = strip_caption or f"Comic strip, {comic.scene} scene"
    return (
        f'<figure class="dorm-comic dorm-comic--n{count}">'
        f'<figcaption class="sr-only">{html.escape(figcaption)}</figcaption>'
        + "".join(panels)
        + "</figure>"
    )


def render_all(text: str, base: str) -> str:
    out: list[str] = []
    last = 0
    for comic in find_comics(text):
        out += [text[last : comic.start], to_html(comic, base), "\n"]
        last = comic.end
    out.append(text[last:])
    return "".join(out)

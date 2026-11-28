import re

# GitHub/GitLab alert syntax (`> [!TIP]`) renders natively on code hosts; the MkDocs hook turns
# it into a Material admonition. A bold first line whose emoji names a cast role selects a
# custom admonition type, so the same source renders as a branded callout on the site.
ALERT_RE = re.compile(
    r"^> \[!(?P<type>NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*\n(?P<body>(?:>[^\n]*(?:\n|$))*)",
    re.MULTILINE,
)
_TITLE_RE = re.compile(r"^\*\*(?P<title>[^*\n]+)\*\*[ \t]*$")

STANDARD = {
    "NOTE": "note",
    "TIP": "tip",
    "IMPORTANT": "info",
    "WARNING": "warning",
    "CAUTION": "danger",
}
CUSTOM = {
    "🐼": ("panda", False),
    "🦀": ("ferris", True),
    "📝": ("sticky", False),
    "💡": ("maya", False),
    "📋": ("report", False),
    "🧪": ("exercise", False),
}


def classify(alert_type: str, title: str) -> tuple[str, bool, str]:
    """Return (admonition type, collapsible, display title) for one alert."""
    for emoji, (kind, collapsible) in CUSTOM.items():
        if title.startswith(emoji):
            return kind, collapsible, title.removeprefix(emoji).strip()
    return STANDARD[alert_type], False, title


def _convert(match: re.Match[str]) -> str:
    lines = [re.sub(r"^> ?", "", ln) for ln in match.group("body").rstrip("\n").splitlines()]
    title = ""
    if lines and (t := _TITLE_RE.match(lines[0].strip())):
        title = t.group("title").strip()
        lines = lines[1:]
    while lines and not lines[0].strip():
        lines = lines[1:]
    kind, collapsible, shown = classify(match.group("type"), title)
    marker = "???" if collapsible else "!!!"
    head = f'{marker} {kind} "{shown}"' if shown else f"{marker} {kind}"
    body = "\n".join(("    " + ln) if ln.strip() else "" for ln in lines)
    return f"{head}\n\n{body}\n\n"


def to_admonitions(text: str) -> str:
    return ALERT_RE.sub(_convert, text)

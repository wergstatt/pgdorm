import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum

_TYPE_SEGMENT = (
    r"(?:feat|fix|perf|refactor|docs|test|build|ci|chore|style|revert|bench)"
    r"(?:\([a-zA-Z0-9_.,/\-]+\))?!?"
)

CONVENTIONAL_RE = re.compile(
    rf"^(?P<prefix>{_TYPE_SEGMENT}(?:,{_TYPE_SEGMENT})*): (?P<subject>\S.*)$"
)

_SEGMENT_RE = re.compile(
    r"^(?P<type>feat|fix|perf|refactor|docs|test|build|ci|chore|style|revert|bench)"
    r"(?:\((?P<scope>[a-zA-Z0-9_.,/\-]+)\))?(?P<breaking>!)?$"
)

BREAKING_FOOTER_RE = re.compile(r"(?m)^BREAKING[ -]CHANGE:\s+\S")

_REPO_COMPARE_URL = "https://gitlab.com/wergstatt/pgdorm/-/compare"

_NOTE_SECTIONS: tuple[tuple[str, frozenset[str]], ...] = (
    ("Added", frozenset({"feat"})),
    ("Fixed", frozenset({"fix", "revert"})),
    ("Performance", frozenset({"perf"})),
    ("Documentation", frozenset({"docs"})),
    ("Refactoring & Internals", frozenset({"refactor", "bench", "test"})),
    ("Build, CI & Dependencies", frozenset({"build", "ci", "chore", "style"})),
)


class BumpLevel(IntEnum):
    NONE = 0
    PATCH = 1
    MINOR = 2
    MAJOR = 3

    def label(self) -> str:
        return self.name.lower()


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedCommit:
    commit_type: str
    scope: str | None
    breaking: bool
    subject: str
    bump: BumpLevel


def parse_conventional_commit(message: str) -> ParsedCommit:
    lines = message.strip().splitlines()
    if not lines:
        raise ValueError("Empty commit message.")
    header = lines[0].strip()
    m = CONVENTIONAL_RE.match(header)
    if m is None:
        raise ValueError(
            f"Commit header does not follow Conventional Commits: {header!r}\n"
            "Expected '<type>[(scope)][!]: <description>' "
            "(e.g. 'feat(query): add LATERAL join' or 'fix!: require PG 18')."
        )
    segments = re.findall(_TYPE_SEGMENT, m.group("prefix"))
    body = "\n".join(lines[1:])
    breaking = bool(BREAKING_FOOTER_RE.search(body))
    highest = BumpLevel.NONE
    primary_type = ""
    primary_scope: str | None = None

    for seg in segments:
        sm = _SEGMENT_RE.match(seg)
        assert sm is not None
        seg_type = sm.group("type")
        seg_scope = sm.group("scope")
        if not primary_type:
            primary_type = seg_type
            primary_scope = seg_scope
        if sm.group("breaking"):
            breaking = True
        if seg_type == "feat":
            seg_bump = BumpLevel.MINOR
        elif seg_type in ("fix", "perf", "revert"):
            seg_bump = BumpLevel.PATCH
        else:
            seg_bump = BumpLevel.NONE
        if seg_bump > highest:
            highest = seg_bump

    bump = BumpLevel.MAJOR if breaking else highest

    return ParsedCommit(
        commit_type=primary_type,
        scope=primary_scope,
        breaking=breaking,
        subject=m.group("subject"),
        bump=bump,
    )


def compute_required_bump(messages: Sequence[str]) -> tuple[BumpLevel, list[str]]:
    highest = BumpLevel.NONE
    invalid: list[str] = []
    for raw in messages:
        first_line = raw.strip().splitlines()[0] if raw.strip() else ""
        if first_line.startswith(("Merge ", 'Revert "')):
            continue
        try:
            parsed = parse_conventional_commit(raw)
        except ValueError as exc:
            invalid.append(str(exc))
            continue
        if parsed.bump > highest:
            highest = parsed.bump
    return highest, invalid


def _format_commit_bullet(parsed: ParsedCommit) -> str:
    prefix = f"**{parsed.scope}**: " if parsed.scope else ""
    return f"- {prefix}{parsed.subject}"


def _section_for_type(commit_type: str) -> str:
    for heading, types in _NOTE_SECTIONS:
        if commit_type in types:
            return heading
    return "Build, CI & Dependencies"


def _collect_release_entries(
    messages: Sequence[str],
) -> tuple[list[str], dict[str, list[str]]]:
    breaking_items: list[str] = []
    grouped: dict[str, list[str]] = {heading: [] for heading, _ in _NOTE_SECTIONS}
    for raw in messages:
        first_line = raw.strip().splitlines()[0] if raw.strip() else ""
        if not first_line or first_line.startswith(("Merge ", 'Revert "')):
            continue
        parsed = parse_conventional_commit(raw)
        if parsed.commit_type == "chore" and parsed.scope == "release" and not parsed.breaking:
            continue
        bullet = _format_commit_bullet(parsed)
        if parsed.breaking:
            breaking_items.append(bullet)
        grouped[_section_for_type(parsed.commit_type)].append(bullet)
    return breaking_items, grouped


def generate_release_notes(
    version: object,
    messages: Sequence[str],
    *,
    prev_tag: str | None = None,
) -> str:
    """Render grouped Markdown release notes from Conventional Commits."""
    breaking_items, grouped = _collect_release_entries(messages)
    blocks: list[str] = []
    if breaking_items:
        blocks.append("### Breaking Changes\n\n" + "\n".join(breaking_items))
    blocks.extend(
        f"### {heading}\n\n" + "\n".join(grouped[heading])
        for heading, _ in _NOTE_SECTIONS
        if grouped[heading]
    )
    if not blocks:
        blocks.append(f"Release `v{version}`.")
    if prev_tag is not None:
        span = f"{prev_tag}...v{version}"
        blocks.append(f"**Full Changelog**: [{span}]({_REPO_COMPARE_URL}/{span})")
    return "\n\n".join(blocks)

"""Typed metadata dataclasses for benchmark scenarios and thematic groups."""

from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True, slots=True)
class BenchScenarioMeta:
    key: str
    slug: str
    number: int
    title: str
    short_title: str
    chart: str
    blurb: str
    methods: tuple[str, ...]
    pgdorm_extra_methods: tuple[str, ...] = ()
    pgdorm_helpers: tuple[str, ...] = ()
    story_path: str | None = None
    story_label: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class BenchGroup:
    title: str
    blurb: str
    keys: tuple[str, ...]

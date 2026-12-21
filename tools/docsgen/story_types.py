"""Story data types shared by `story.py` and section modules."""

from dataclasses import dataclass
from typing import Literal

# `Page.label` needs the act table, which itself is built from these types.
lazy from docsgen.story import acts_for_section

type Kind = Literal["home", "guide", "story-map", "prologue", "act", "chapter", "epilogue", "ref"]
type Section = Literal[
    "Home",
    "Get Started",
    "Feature Guides",
    "The Story",
    "Cookbook",
    "Benchmarks",
    "Adopt Existing Databases",
    "Reference",
]

ROMAN = ("", "I", "II", "III", "IV", "V", "VI")


@dataclass(frozen=True, kw_only=True, slots=True)
class Act:
    number: int
    title: str
    period: str
    tagline: str
    scene: str
    erd: str | None = None
    tech_nav: str = ""
    label_override: str = ""

    @property
    def label(self) -> str:
        return self.label_override or f"Act {ROMAN[self.number]}"


@dataclass(frozen=True, kw_only=True, slots=True)
class Page:
    path: str
    title: str
    nav: str
    kind: Kind
    section: Section
    group: str | None = None
    act: int | None = None
    chapter: int | None = None
    clock: str = ""
    example: str | None = None
    difficulty: int = 0
    features: tuple[str, ...] = ()
    pitch: str = ""
    scene: str = ""
    deep_dives: tuple[str, ...] = ()
    wire: bool = True
    description: str = ""
    tech_nav: str = ""

    @property
    def label(self) -> str:
        if self.kind == "chapter":
            return f"Chapter {self.chapter}"
        if self.kind == "act" and self.act is not None:
            return acts_for_section(self.section)[self.act - 1].label
        return self.nav


@dataclass(frozen=True, kw_only=True, slots=True)
class ChapterSpec:
    number: int
    path: str
    nav: str
    act: int
    clock: str
    example: str
    difficulty: int
    features: tuple[str, ...]
    pitch: str
    scene: str
    tech_nav: str = ""
    deep_dives: tuple[str, ...] = ()
    wire: bool = True

    def to_page(
        self,
        *,
        dir_prefix: str,
        section: Section = "The Story",
        group: str | None = None,
        act_override: int | None = None,
    ) -> Page:
        return Page(
            path=f"{dir_prefix}/{self.path}",
            title=f"Chapter {self.number} — {self.nav}",
            nav=self.nav,
            kind="chapter",
            section=section,
            group=group,
            act=self.act if act_override is None else act_override,
            chapter=self.number,
            clock=self.clock,
            example=self.example,
            difficulty=self.difficulty,
            features=self.features,
            pitch=self.pitch,
            scene=self.scene,
            deep_dives=self.deep_dives,
            wire=self.wire,
            tech_nav=self.tech_nav,
        )

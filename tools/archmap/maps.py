from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from archmap.dot import crates_dot, modules_dot, packages_dot, rust_modules_dot
from archmap.paths import DIAGRAMS_DIR
from archmap.pygraph import python_graph
from archmap.rustgraph import crates, rust_modules

type Source = Literal["python", "cargo", "cargo-modules"]
MIGRATE = tuple(
    f"pgdorm.migrate.{n}" for n in ("_catalog", "_plan", "_exec", "_assimilate", "_cli")
)
RUST_CRATES = (
    "pgdorm-ir",
    "pgdorm-erd",
    "pgdorm-compiler",
    "pgdorm-wire",
    "pgdorm-wirecov",
    "pgdorm-py",
)


@dataclass(frozen=True, kw_only=True, slots=True)
class Diagram:
    stem: str
    title: str
    source: Source
    build: Callable[[], str]

    @property
    def path(self) -> Path:
        return DIAGRAMS_DIR / f"{self.stem}.svg"


def _rust(crate: str) -> Diagram:
    return Diagram(
        stem=f"arch-rust-{crate.removeprefix('pgdorm-')}",
        title=f"Module dependencies inside the {crate} crate",
        source="cargo-modules",
        build=lambda: rust_modules_dot(rust_modules(crate)),
    )


DIAGRAMS: tuple[Diagram, ...] = (
    Diagram(
        stem="arch-packages",
        title="pgdorm Python package layers, from pgdorm.testing down to the Rust extension",
        source="python",
        build=lambda: packages_dot(python_graph()),
    ),
    Diagram(
        stem="arch-model",
        title="Module dependencies inside pgdorm.model",
        source="python",
        build=lambda: modules_dot(python_graph(), ("pgdorm.model",), "model"),
    ),
    Diagram(
        stem="arch-query",
        title="Module dependencies inside pgdorm.query",
        source="python",
        build=lambda: modules_dot(python_graph(), ("pgdorm.query",), "query"),
    ),
    Diagram(
        stem="arch-view",
        title="Module dependencies inside pgdorm.view",
        source="python",
        build=lambda: modules_dot(python_graph(), ("pgdorm.view",), "view"),
    ),
    Diagram(
        stem="arch-routine",
        title="Module dependencies inside pgdorm.routine",
        source="python",
        build=lambda: modules_dot(python_graph(), ("pgdorm.routine",), "routine"),
    ),
    Diagram(
        stem="arch-plpgsql",
        title="Module dependencies inside pgdorm.plpgsql",
        source="python",
        build=lambda: modules_dot(python_graph(), ("pgdorm.plpgsql",), "plpgsql"),
    ),
    Diagram(
        stem="arch-trigger",
        title="Module dependencies inside pgdorm.trigger",
        source="python",
        build=lambda: modules_dot(python_graph(), ("pgdorm.trigger",), "trigger"),
    ),
    Diagram(
        stem="arch-runtime",
        title="Module dependencies inside pgdorm.runtime",
        source="python",
        build=lambda: modules_dot(python_graph(), ("pgdorm.runtime",), "runtime"),
    ),
    Diagram(
        stem="arch-migrate",
        title="Module dependencies inside the five pgdorm.migrate sub-layers",
        source="python",
        build=lambda: modules_dot(python_graph(), MIGRATE, "migrate"),
    ),
    Diagram(
        stem="arch-testing",
        title="Module dependencies inside pgdorm.testing",
        source="python",
        build=lambda: modules_dot(python_graph(), ("pgdorm.testing",), "testing"),
    ),
    Diagram(
        stem="arch-crates",
        title="Cargo workspace crates and how they depend on each other",
        source="cargo",
        build=lambda: crates_dot(crates()),
    ),
    *(_rust(c) for c in RUST_CRATES),
)

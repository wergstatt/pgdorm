from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from archmap.constellation import render_constellation_svg
from archmap.dot import modules_dot, packages_dot
from archmap.paths import DIAGRAMS_DIR
from archmap.pygraph import python_graph

type Source = Literal["python"]
type DiagramKind = Literal["dot", "svg"]
MODEL = tuple(f"pgdorm.model.{n}" for n in ("_expr", "_fields", "_rules", "_schema"))
QUERY = tuple(f"pgdorm.query.{n}" for n in ("_clauses", "_ast", "_compile"))
RUNTIME = tuple(f"pgdorm.runtime.{n}" for n in ("_primitives", "_sql_cov", "_exec", "_pool"))
MIGRATE = tuple(f"pgdorm.migrate.{n}" for n in ("_catalog", "_plan", "_exec", "_cli"))
CODEGRAPH = tuple(
    f"pgdorm.codegraph.{n}" for n in ("_extract", "_schema", "_sync", "_query", "_cli")
)


@dataclass(frozen=True, kw_only=True, slots=True)
class Diagram:
    stem: str
    title: str
    source: Source
    build: Callable[[], str]
    kind: DiagramKind = "dot"

    @property
    def path(self) -> Path:
        return DIAGRAMS_DIR / f"{self.stem}.svg"


DIAGRAMS: tuple[Diagram, ...] = (
    Diagram(
        stem="arch-packages",
        title="pgdorm Python package layers, from pgdorm.codegraph down to pgdorm._compat",
        source="python",
        build=lambda: packages_dot(python_graph()),
    ),
    Diagram(
        stem="arch-model",
        title="Module dependencies inside the four pgdorm.model sub-layers",
        source="python",
        build=lambda: modules_dot(python_graph(), MODEL, "model"),
    ),
    Diagram(
        stem="arch-query",
        title="Module dependencies inside the three pgdorm.query sub-layers",
        source="python",
        build=lambda: modules_dot(python_graph(), QUERY, "query"),
    ),
    Diagram(
        stem="arch-runtime",
        title="Module dependencies inside the four pgdorm.runtime sub-layers",
        source="python",
        build=lambda: modules_dot(python_graph(), RUNTIME, "runtime"),
    ),
    Diagram(
        stem="arch-migrate",
        title="Module dependencies inside the four pgdorm.migrate sub-layers",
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
        stem="arch-codegraph",
        title="Module dependencies inside the five pgdorm.codegraph sub-layers",
        source="python",
        build=lambda: modules_dot(python_graph(), CODEGRAPH, "codegraph"),
    ),
    Diagram(
        stem="arch-constellation",
        title="pgdorm Pure-Python Architectural Constellation",
        source="python",
        kind="svg",
        build=render_constellation_svg,
    ),
)

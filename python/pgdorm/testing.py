"""First-class testing helpers for pgdorm (PostgreSQL 18+ harness & visual README generator)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from pgdorm.pool import Pool
from pgdorm.table import Table, to_mermaid_erd


@dataclass(frozen=True, slots=True)
class PgContainerInfo:
    """Connection metadata for a running PostgreSQL test container."""

    major_version: int
    host: str
    port: int
    user: str
    password: str
    database: str

    @property
    def dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"


@dataclass(frozen=True, slots=True)
class SpecRecord:
    """Captured SQL, RTT count, and PG EXPLAIN summary for one executable spec test."""

    test_name: str
    sql: str
    rtts: int
    plan_summary: str


class TestDB(Pool):
    """Test-scoped Pool pinned to an isolated PostgreSQL schema."""

    __test__ = False
    __slots__ = ("schema",)

    def __init__(self, pool: Pool, schema: str) -> None:
        super().__init__(pool._rust, search_path=schema)
        self.schema = schema


_SCHEMA_QUAL_RE = re.compile(r'"t_[0-9a-f]{12}"\.')


def normalize_sql_for_docs(sql: str) -> str:
    """Strip ephemeral per-test schema prefixes (`\"t_<hex>\".`) for stable README snapshots."""
    return _SCHEMA_QUAL_RE.sub("", sql)


def render_scenario_readme(
    *,
    title: str,
    overview: str,
    tables: list[type[Table]],
    records: list[SpecRecord],
    schema_file: str = "schema.py",
    test_file: str,
) -> str:
    """Render a crisp, visually scannable GitHub README with Mermaid ERD + SQL/RTT/Plan table."""
    erd = to_mermaid_erd(*tables)
    lines = [
        f"# {title}",
        "",
        overview.strip(),
        "",
        f"> Source: [{schema_file}](./{schema_file}) · [{test_file}](./{test_file})",
        "",
        "## Schema",
        "",
        erd.rstrip(),
        "",
        "## Verified Queries, Round-Trips & PostgreSQL 18 Plans",
        "",
        "| Spec | RTTs | Canonical SQL | PG 18 Plan (`enable_seqscan = off`) |",
        "| --- | :---: | --- | --- |",
    ]
    for rec in records:
        sql_esc = normalize_sql_for_docs(rec.sql).replace("|", "\\|")
        plan_esc = rec.plan_summary.replace("|", "\\|")
        lines.append(f"| `{rec.test_name}` | **{rec.rtts}** | `{sql_esc}` | `{plan_esc}` |")
    lines.append("")
    return "\n".join(lines)


def write_or_check_readme(path: Path, content: str, *, update: bool, check: bool) -> None:
    """Update README on `--update-readmes` or assert zero drift on `--check-readmes`."""
    if update:
        path.write_text(content, encoding="utf-8")
    elif check:
        if not path.exists():
            raise AssertionError(f"Missing generated README: {path} (run pytest --update-readmes)")
        actual = path.read_text(encoding="utf-8")
        if actual != content:
            raise AssertionError(
                f"README drift detected in {path}. Run `uv run pytest --update-readmes` to sync."
            )

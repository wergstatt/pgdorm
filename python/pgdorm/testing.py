import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID

from pgdorm.compile import PoolMode
from pgdorm.pool import Pool
from pgdorm.table import Range, Table, to_svg_erd
from pgdorm.trace import ExplainPlan, Trace


@dataclass(frozen=True, kw_only=True, slots=True)
class PgContainerInfo:
    """Connection metadata for a running PostgreSQL (optionally via PgBouncer) test container."""

    major_version: int
    host: str
    port: int
    user: str
    password: str
    database: str
    pgbouncer: bool = False

    @property
    def dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"

    @property
    def pool_mode(self) -> PoolMode:
        return "transaction" if self.pgbouncer else "direct"


@dataclass(frozen=True, kw_only=True, slots=True)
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
        super().__init__(pool._rust, search_path=schema, pool_mode=pool._pool_mode)
        self.schema = schema


_SCHEMA_QUAL_RE = re.compile(r'"t_[0-9a-f]{12}"\.')
_PG_PARAM_SUFFIX_RE = re.compile(r"\[pg\d+\]")


def normalize_sql_for_docs(sql: str) -> str:
    """Strip ephemeral per-test schema prefixes (`\"t_<hex>\".`) for stable README snapshots."""
    return _SCHEMA_QUAL_RE.sub("", sql)


def _format_type_name(val: Any) -> str:
    if isinstance(val, list):
        if not val:
            return "list"
        elem_types = sorted({type(x).__name__ for x in val})
        return f"list[{' | '.join(elem_types)}]"
    return type(val).__name__


def _format_value(val: Any, indent: int = 0) -> str:
    pad = " " * indent
    inner_pad = " " * (indent + 2)
    if isinstance(val, Table):
        cls = type(val)
        lines = [f"{cls.__name__}("]
        for col_name in cls.__pg_column_order__:
            c = cls.__pg_columns__[col_name]
            v = getattr(val, c.slot_name)
            lines.append(
                f"{inner_pad}{col_name}: {_format_type_name(v)} = {_format_value(v, indent + 2)},"
            )
        lines.append(f"{pad})")
        return "\n".join(lines)
    if isinstance(val, Range):
        if val.empty:
            return "Range(empty)"
        lb = "[" if val.lower_inc else "("
        ub = "]" if val.upper_inc else ")"
        lo = _format_value(val.lower, indent)
        hi = _format_value(val.upper, indent)
        return f"Range({lb}{lo}, {hi}{ub})"
    if isinstance(val, Enum):
        return f"{type(val).__name__}.{val.name}"
    if isinstance(val, UUID):
        return f"<UUID(v{val.version})>"
    if isinstance(val, datetime):
        if val.tzinfo is None:
            return "<datetime(naive)>"
        tz = "UTC" if val.tzinfo == UTC else str(val.tzinfo)
        return f"<datetime({tz})>"
    if isinstance(val, ExplainPlan):
        norm_sql = normalize_sql_for_docs(val.sql)
        sql_lines = "\n".join(f"{inner_pad}  {ln}" if ln else "" for ln in norm_sql.splitlines())
        tree_lines = "\n".join(f"{inner_pad}  {ln}" for ln in val.format_structure().splitlines())
        return f"ExplainPlan(\n{inner_pad}sql:\n{sql_lines}\n{inner_pad}plan:\n{tree_lines}\n{pad})"
    if isinstance(val, Trace):
        lines = [f"Trace(rtts={val.rtts}, statements={val.statement_count}, flushes=["]
        for ev in val.events:
            lines.append(f"{inner_pad}Wave(sync={ev.sync_count}, sql=[")
            for st in ev.statements:
                norm = normalize_sql_for_docs(st.sql)
                indented = "\n".join(
                    f"{inner_pad}    {ln}" if ln else "" for ln in norm.splitlines()
                )
                lines.append(f"{inner_pad}  ---")
                lines.append(indented)
            lines.append(f"{inner_pad}]),")
        lines.append(f"{pad}])")
        return "\n".join(lines)
    if isinstance(val, list):
        if not val:
            return "[]"
        if isinstance(val[0], Table):
            lines = ["["]
            for item in val:
                lines.append(f"{inner_pad}{_format_value(item, indent + 2)},")
            lines.append(f"{pad}]")
            return "\n".join(lines)
        return "[" + ", ".join(_format_value(x, indent) for x in val) + "]"
    if isinstance(val, tuple):
        return "(" + ", ".join(_format_value(x, indent) for x in val) + ")"
    return repr(val)


def make_syrupy_extension() -> type[Any]:
    """Build a `syrupy` `AmberSnapshotExtension` tailored for typed `pgdorm` models & traces."""
    from syrupy.extensions.amber import AmberSnapshotExtension

    class PgdormSnapshotExtension(AmberSnapshotExtension):
        @classmethod
        def get_snapshot_name(cls, *, test_location: Any, index: Any = 0) -> str:
            base = _PG_PARAM_SUFFIX_RE.sub("", str(test_location.snapshot_name))
            if isinstance(index, str):
                return f"{base}[{index}]"
            if index:
                return f"{base}.{index}"
            return base

        def serialize(self, data: Any, **kwargs: Any) -> str:
            if isinstance(data, (Table, Trace, ExplainPlan, Range, UUID, datetime, tuple)) or (
                isinstance(data, list)
                and bool(data)
                and isinstance(data[0], (Table, ExplainPlan, Range, tuple))
            ):
                return _format_value(data)
            return super().serialize(data, **kwargs)

    return PgdormSnapshotExtension


def render_scenario_readme(
    *,
    title: str,
    overview: str,
    tables: list[type[Table]],
    records: list[SpecRecord],
    schema_file: str = "schema.py",
    test_file: str,
    svg_file: str = "schema.svg",
) -> tuple[str, str]:
    svg = to_svg_erd(*tables)
    lines = [
        f"# {title}",
        "",
        overview.strip(),
        "",
        f"> Source: [{schema_file}](./{schema_file}) · [{test_file}](./{test_file})",
        "",
        "## Schema",
        "",
        f"![Schema ERD](./{svg_file})",
        "",
        "## Verified Queries & PostgreSQL 18 Plans",
        "",
    ]
    for rec in records:
        rtt_label = "1 RTT" if rec.rtts == 1 else f"{rec.rtts} RTTs"
        plan_pretty = rec.plan_summary.replace(" -> ", " → ")
        sql_clean = normalize_sql_for_docs(rec.sql)
        lines.extend(
            [
                f"### `{rec.test_name}`",
                "",
                f"- **Round-trips:** {rtt_label}",
                f"- **PG 18 Plan (`enable_seqscan = off`):** `{plan_pretty}`",
                "",
                "```sql",
                sql_clean,
                "```",
                "",
            ]
        )
    return "\n".join(lines), svg


def write_or_check_readme(
    readme_path: Path,
    content: str,
    *,
    svg_content: str | None = None,
    svg_name: str = "schema.svg",
    update: bool,
    check: bool,
) -> None:
    """Update README + SVG on `--update-readmes` or assert zero drift on `--check-readmes`."""
    targets: list[tuple[Path, str]] = [(readme_path, content)]
    if svg_content is not None:
        targets.append((readme_path.with_name(svg_name), svg_content))

    for path, expected in targets:
        if update:
            path.write_text(expected, encoding="utf-8")
        elif check:
            if not path.exists():
                raise AssertionError(
                    f"Missing generated artifact: {path} (run pytest --update-readmes)"
                )
            actual = path.read_text(encoding="utf-8")
            if actual != expected:
                raise AssertionError(
                    f"Artifact drift detected in {path}. Run `uv run pytest --update-readmes`."
                )

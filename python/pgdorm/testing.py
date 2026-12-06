import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from functools import singledispatch
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

lazy from syrupy.extensions.amber import AmberSnapshotExtension
lazy from testcontainers.community.postgres import PostgresContainer
lazy from testcontainers.core.config import testcontainers_config
lazy from testcontainers.core.docker_client import DockerClient

import pgdorm
from pgdorm import (
    Executable,
    PgValue,
    Pool,
    Range,
    Table,
)
from pgdorm import compile as compile_query
from pgdorm.typing import CompiledQuery, ExplainPlan, Trace

__all__ = [
    "PG18_IMAGE",
    "PgContainerInfo",
    "SnapshotValue",
    "TestDB",
    "assert_compiles",
    "compile_query",
    "make_syrupy_extension",
    "normalize_sql_for_docs",
    "postgres_container",
    "write_or_check_readme",
]

PG18_IMAGE = "postgres:18-alpine"

type _SnapshotAtom = Table | Trace | ExplainPlan | PgValue
type SnapshotValue = _SnapshotAtom | Sequence[SnapshotValue]


class _TestLocationProto(Protocol):
    @property
    def snapshot_name(self) -> str: ...


class _SnapshotExtensionProto(Protocol):
    def __init__(self) -> None: ...
    @classmethod
    def get_snapshot_name(
        cls, *, test_location: _TestLocationProto, index: int | str = 0
    ) -> str: ...
    def serialize(
        self,
        data: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize accepts any value
        **kwargs: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize kwargs
    ) -> str: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class PgContainerInfo:
    """Connection metadata for a running PostgreSQL test container or external `--dsn`."""

    major_version: int
    host: str
    port: int
    user: str
    password: str
    database: str
    pgbouncer: bool = False
    container_id: str | None = None
    dsn_override: str | None = None
    pool_mode_override: pgdorm.enums.PoolMode | None = None
    admin_dsn: str | None = None

    @property
    def dsn(self) -> str:
        if self.dsn_override is not None:
            return self.dsn_override
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"

    @property
    def pool_mode(self) -> pgdorm.enums.PoolMode:
        if self.pool_mode_override is not None:
            return self.pool_mode_override
        return pgdorm.enums.PoolMode.TRANSACTION if self.pgbouncer else pgdorm.enums.PoolMode.DIRECT

    @property
    def is_external(self) -> bool:
        return self.dsn_override is not None


class TestDB(Pool):
    """Test-scoped Pool pinned to an isolated PostgreSQL schema or database."""

    __test__ = False
    __slots__ = ("dsn", "schema")

    def __init__(self, pool: Pool, schema: str, *, dsn: str = "") -> None:
        super().__init__(pool._rust, search_path=schema, pool_mode=pool._pool_mode)
        self.schema = schema
        self.dsn = dsn


_SCHEMA_QUAL_RE = re.compile(r'"?(?:t_[0-9a-f]{12}|dorm_(?:ro|rw)_[a-z0-9_]+)"?\.')
_SCHEMA_NAME_RE = re.compile(r'"?\b(?:t_[0-9a-f]{12}|dorm_(?:ro|rw)_[a-z0-9_]+)\b"?')
_PG_PARAM_SUFFIX_RE = re.compile(r"\[pg\d+\]")
_SNAPSHOT_TYPES = (Table, Trace, ExplainPlan, Range, UUID, datetime, tuple)
_SNAPSHOT_LIST_ELEMS = (Table, ExplainPlan, Range, tuple)


def normalize_sql_for_docs(sql: str) -> str:
    """Strip ephemeral per-test schema prefixes (`\"t_<hex>\".`) and name bare ones `<schema>`."""
    return _SCHEMA_NAME_RE.sub("<schema>", _SCHEMA_QUAL_RE.sub("", sql))


def assert_compiles(
    stmt: Executable[object],
    expected_sql: str,
    *,
    param_types: Sequence[str] | None = None,
    search_path: str | None = None,
    cacheable: bool | None = None,
    requires_pg19: bool | None = None,
) -> CompiledQuery:
    """Compile `stmt` and assert canonical SQL plus optional parameter/capability metadata."""
    compiled = compile_query(stmt, search_path=search_path)
    assert compiled.sql == expected_sql, (
        f"Compiled SQL mismatch:\n--- actual ---\n{compiled.sql}\n--- expected ---\n{expected_sql}"
    )
    if param_types is not None:
        assert tuple(compiled.param_types) == tuple(param_types), (
            f"param_types mismatch: {compiled.param_types!r} != {tuple(param_types)!r}"
        )
    if cacheable is not None:
        assert compiled.cacheable is cacheable
    if requires_pg19 is not None:
        assert compiled.requires_pg19 is requires_pg19
    return compiled


def _format_type_name(val: SnapshotValue) -> str:
    match val:
        case list() if not val:
            return "list"
        case list():
            elem_types = sorted({type(x).__name__ for x in val})
            return f"list[{' | '.join(elem_types)}]"
        case _:
            return type(val).__name__


@singledispatch
def _format_value(val: SnapshotValue, indent: int = 0) -> str:
    _ = indent
    return repr(val)


@_format_value.register(Table)
def _(val: Table, indent: int = 0) -> str:
    pad, inner_pad = " " * indent, " " * (indent + 2)
    cls = type(val)
    lines = [f"{cls.__name__}("]
    for col_name in cls.__pg_column_order__:
        c = cls.__pg_columns__[col_name]
        v: SnapshotValue = getattr(val, c.slot_name)
        lines.append(
            f"{inner_pad}{col_name}: {_format_type_name(v)} = {_format_value(v, indent + 2)},"
        )
    lines.append(f"{pad})")
    return "\n".join(lines)


@_format_value.register(Range)
def _(val: Range[PgValue], indent: int = 0) -> str:
    if val.empty:
        return "Range(empty)"
    lb = "[" if val.lower_inc else "("
    ub = "]" if val.upper_inc else ")"
    return f"Range({lb}{_format_value(val.lower, indent)}, {_format_value(val.upper, indent)}{ub})"


@_format_value.register(Enum)
def _(val: Enum, indent: int = 0) -> str:
    _ = indent
    return f"{type(val).__name__}.{val.name}"


@_format_value.register(UUID)
def _(val: UUID, indent: int = 0) -> str:
    _ = indent
    return f"<UUID(v{val.version})>"


@_format_value.register(datetime)
def _(val: datetime, indent: int = 0) -> str:
    _ = indent
    if val.tzinfo is None:
        return "<datetime(naive)>"
    tz = "UTC" if val.tzinfo == UTC else str(val.tzinfo)
    return f"<datetime({tz})>"


@_format_value.register(ExplainPlan)
def _(val: ExplainPlan, indent: int = 0) -> str:
    pad, inner_pad = " " * indent, " " * (indent + 2)
    norm_sql = normalize_sql_for_docs(val.sql)
    sql_lines = "\n".join(f"{inner_pad}  {ln}" if ln else "" for ln in norm_sql.splitlines())
    tree_lines = "\n".join(f"{inner_pad}  {ln}" for ln in val.format_structure().splitlines())
    return f"ExplainPlan(\n{inner_pad}sql:\n{sql_lines}\n{inner_pad}plan:\n{tree_lines}\n{pad})"


@_format_value.register(Trace)
def _(val: Trace, indent: int = 0) -> str:
    pad, inner_pad = " " * indent, " " * (indent + 2)
    lines = [f"Trace(rtts={val.rtts}, statements={val.statement_count}, flushes=["]
    for ev in val.events:
        lines.append(f"{inner_pad}Wave(sync={ev.sync_count}, sql=[")
        for st in ev.statements:
            norm = normalize_sql_for_docs(st.sql)
            indented = "\n".join(f"{inner_pad}    {ln}" if ln else "" for ln in norm.splitlines())
            lines.append(f"{inner_pad}  ---")
            lines.append(indented)
        lines.append(f"{inner_pad}]),")
    lines.append(f"{pad}])")
    return "\n".join(lines)


@_format_value.register(list)
def _(val: list[SnapshotValue], indent: int = 0) -> str:
    if not val:
        return "[]"
    match val[0]:
        case Table():
            pad, inner_pad = " " * indent, " " * (indent + 2)
            lines = ["["]
            for item in val:
                lines.append(f"{inner_pad}{_format_value(item, indent + 2)},")
            lines.append(f"{pad}]")
            return "\n".join(lines)
        case _:
            return "[" + ", ".join(_format_value(x, indent) for x in val) + "]"


@_format_value.register(tuple)
def _(val: tuple[SnapshotValue, ...], indent: int = 0) -> str:
    return "(" + ", ".join(_format_value(x, indent) for x in val) + ")"


def make_syrupy_extension() -> type[_SnapshotExtensionProto]:
    """Build a `syrupy` `AmberSnapshotExtension` tailored for typed `pgdorm` models & traces."""

    class PgdormSnapshotExtension(AmberSnapshotExtension):
        @classmethod
        def get_snapshot_name(
            cls, *, test_location: _TestLocationProto, index: int | str = 0
        ) -> str:
            base = _PG_PARAM_SUFFIX_RE.sub("", str(test_location.snapshot_name))
            match index:
                case str():
                    return f"{base}[{index}]"
                case _ if index:
                    return f"{base}.{index}"
                case _:
                    return base

        def serialize(
            self,
            data: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize override
            **kwargs: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize override
        ) -> str:
            if isinstance(data, _SNAPSHOT_TYPES) or (
                isinstance(data, list) and bool(data) and isinstance(data[0], _SNAPSHOT_LIST_ELEMS)
            ):
                return _format_value(data)
            return super().serialize(data, **kwargs)

    return PgdormSnapshotExtension


def postgres_container(
    *,
    image: str = PG18_IMAGE,
    username: str = "postgres",
    password: str = "pgdorm_test_password",  # noqa: S107 — local testcontainer default
    dbname: str = "pgdorm",
    command: str | None = None,
) -> PostgresContainer:
    """Build a configured `testcontainers` PostgreSQL container (`driver=None`, `PG18_IMAGE`).

    Defers connecting to the Docker daemon until `get_docker_client()` / `start()` is invoked,
    so callers can construct and inspect the container config even when no daemon is reachable.
    """

    class _LazyPostgresContainer(PostgresContainer):
        _lazy_docker: DockerClient | None = None

        def __init__(self) -> None:
            self.env = {}
            self.ports = {}
            self.volumes = {}
            self.tmpfs = {}
            self.image = testcontainers_config.hub_image_name_prefix + image
            self._container = None
            self._command = command
            self._name = None
            self._network = None
            self._network_aliases = None
            self._kwargs = {}
            self._wait_strategy = None
            self._cached_container_info = None
            self._transferable_specs = []
            self.username = username
            self.password = password
            self.dbname = dbname
            self.port = 5432
            self.driver = ""
            self.with_exposed_ports(self.port)

        def get_docker_client(self) -> DockerClient:
            if self._lazy_docker is None:
                self._lazy_docker = DockerClient()
            return self._lazy_docker

    return _LazyPostgresContainer()


def write_or_check_readme(readme_path: Path, content: str, *, update: bool, check: bool) -> None:
    """Update a generated README on `--update-readmes` or assert zero drift on `--check-readmes`."""
    if update:
        readme_path.write_text(content, encoding="utf-8")
    elif check:
        if not readme_path.exists():
            raise AssertionError(
                f"Missing generated artifact: {readme_path} (run pytest --update-readmes)"
            )
        if readme_path.read_text(encoding="utf-8") != content:
            raise AssertionError(
                f"Artifact drift detected in {readme_path}. Run `uv run pytest --update-readmes`."
            )

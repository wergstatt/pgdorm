from collections.abc import Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from pgdorm_wirecov._cli import SqlCovCmd, execute_sql_cov_cmd
from pgdorm_wirecov._pgdorm_wirecov import engine_version


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCovOptions:
    dsn: Annotated[
        str | None,
        Parameter(help="PostgreSQL DSN (default: $DATABASE_URL or [tool.pgdorm].dsn)."),
    ] = None
    config: Annotated[
        Path | None,
        Parameter(help="Path to pyproject.toml containing [tool.pgdorm]."),
    ] = None
    as_json: Annotated[bool, Parameter(name="--json", negative="", help="Emit JSON output.")] = (
        False
    )
    listen: Annotated[
        str,
        Parameter(help="Loopback address HOST:PORT for the proxy (default: 127.0.0.1:0)."),
    ] = "127.0.0.1:0"
    report: Annotated[
        tuple[str, ...],
        Parameter(
            name="--report",
            negative="",
            help=(
                "Repeatable report spec: 'term', 'term-missing' (default), 'json:<path>', "
                "'lcov:<path>', 'cobertura:<path>', 'codequality:<path>', or 'probes:<path>'."
            ),
        ),
    ] = ()
    fail_under: Annotated[
        float | None,
        Parameter(help="Exit non-zero if SQL branch coverage is below MIN (0..100)."),
    ] = None
    fail_on_probe_error: Annotated[
        bool,
        Parameter(negative="", help="Exit non-zero if any SQL coverage probe errored."),
    ] = False
    fail_on_unprobeable: Annotated[
        bool,
        Parameter(negative="", help="Exit non-zero if any observed query was unprobeable."),
    ] = False
    include_pg_catalog: Annotated[
        bool,
        Parameter(
            negative="",
            help="Include pg_catalog / information_schema driver queries in the report.",
        ),
    ] = False
    capture_probe_sql: Annotated[
        bool,
        Parameter(
            negative="",
            help="Retain compiled probe SQL in JSON output (auto-enabled for probes:<path>).",
        ),
    ] = False
    base_dir: Annotated[
        Path | None,
        Parameter(help="Base directory for repo-relative POSIX paths in reports."),
    ] = None
    source_map: Annotated[
        Path | None,
        Parameter(help="Optional JSON source map attributing external SQL to source files."),
    ] = None
    dsn_env: Annotated[
        tuple[str, ...],
        Parameter(
            name="--dsn-env",
            negative="",
            help="Environment variable(s) set to the proxy DSN in wrapped child processes.",
        ),
    ] = ()

    def to_cmd(self, command: tuple[str, ...]) -> SqlCovCmd:
        return SqlCovCmd(
            dsn=self.dsn,
            config=self.config,
            as_json=self.as_json,
            listen=self.listen,
            reports=self.report,
            fail_under=self.fail_under,
            fail_on_probe_error=self.fail_on_probe_error,
            fail_on_unprobeable=self.fail_on_unprobeable,
            include_pg_catalog=self.include_pg_catalog,
            capture_probe_sql=self.capture_probe_sql,
            base_dir=self.base_dir,
            source_map=self.source_map,
            dsn_envs=self.dsn_env or ("DATABASE_URL",),
            command=command,
        )


def _cmd_sql_cov(
    command: Annotated[
        tuple[str, ...],
        Parameter(
            allow_leading_hyphen=True,
            help="Optional command after `--` to run with DATABASE_URL/PGHOST/PGPORT set.",
        ),
    ] = (),
    /,
    *,
    options: Annotated[SqlCovOptions, Parameter(name="*")] = SqlCovOptions(),
) -> Coroutine[None, None, int]:
    return execute_sql_cov_cmd(options.to_cmd(command))


def register_sql_cov_command(app: App) -> None:
    app.command(
        _cmd_sql_cov,
        name="sql-cov",
        help="Run a local PG v3 wire proxy to measure structural SQL AST branch coverage.",
    )


def build_standalone_app() -> App:
    app = App(
        name="pgdorm-wirecov",
        help="Run a local PG v3 wire proxy to measure structural SQL AST branch coverage.",
        version=f"pgdorm-wirecov {engine_version()}",
        version_flags=("-V", "--version"),
    )
    app.default(_cmd_sql_cov)
    return app

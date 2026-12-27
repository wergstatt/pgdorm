"""Fresh-database onboarding verifier: proves every example works following `first-shift.md` only.

Uses an existing PostgreSQL 19 server (`--dsn` / `PGDORM_TEST_DSN`) or spins up a plain
`postgres:19-alpine` container, applies ONLY the SQL documented in `docs/guide/first-shift.md`
(`CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;`; pgdorm installs extensions such as
`btree_gist` itself), and executes every `examples/<slug>.py` script against its own clean
`template0` database created over the native wire protocol.
"""

import asyncio
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit, urlunsplit

import typer

import pgdorm as pgd
from pgdorm.testing import postgres_container

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
_EXAMPLE_RE = re.compile(r"^[a-z][a-z0-9_]*\.py$")


def discover_examples() -> list[Path]:
    return sorted(p for p in EXAMPLES_DIR.glob("*.py") if _EXAMPLE_RE.match(p.name))


def _replace_db(dsn: str, db_name: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{db_name}", parts.query, parts.fragment))


async def _run_example(
    path: Path,
    admin_pool: pgd.Pool,
    admin_dsn: str,
    sem: asyncio.Semaphore,
) -> str | None:
    async with sem:
        db_name = f"ex_{path.stem}"
        await admin_pool.drop_database(db_name, if_exists=True, force=True)
        await admin_pool.create_database(db_name, template="template0")
        env = os.environ.copy()
        env["DATABASE_URL"] = _replace_db(admin_dsn, db_name)
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                str(path),
                cwd=REPO_ROOT,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await proc.communicate()
        finally:
            await admin_pool.drop_database(db_name, if_exists=True, force=True)
        if proc.returncode == 0:
            return None
        text = (stderr_b or stdout_b).decode("utf-8", errors="replace").strip()
        tail = text.splitlines()[-4:]
        return f"{path.name}: exit {proc.returncode} — {' | '.join(tail)}"


def _split_bootstrap(examples: list[Path]) -> tuple[Path, list[Path]]:
    # Run the first migration example alone so database-wide `_pgdm` ledger + `btree_gist`
    # extension creation happens once without concurrent DDL races on an empty database.
    boot = next((p for p in examples if "mig_internship" in p.name), examples[0])
    rest = [p for p in examples if p != boot]
    return boot, rest


async def _run_all(examples: list[Path], base_dsn: str) -> list[str]:
    admin_dsn = _replace_db(base_dsn, "postgres")
    workers = max(1, min(8, os.cpu_count() or 4, len(examples)))
    sem = asyncio.Semaphore(workers)
    failures: list[str] = []
    async with await pgd.Pool.connect(admin_dsn, max_size=workers) as admin_pool:
        boot, rest = _split_bootstrap(examples)
        if err := await _run_example(boot, admin_pool, admin_dsn, sem):
            failures.append(err)
        results = await asyncio.gather(*(_run_example(p, admin_pool, admin_dsn, sem) for p in rest))
        failures.extend(err for err in results if err is not None)
    return failures


_APP = typer.Typer(
    name="docs_fresh_db_check.py",
    help="Verify all examples on a fresh PG 19 DB.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command()
def _run_cli(
    *,
    dsn: Annotated[str | None, typer.Option("--dsn", help="Existing PG 19 DSN.")] = None,
) -> None:
    examples = discover_examples()
    if not examples:
        print("FAIL: no example scripts found in examples/", file=sys.stderr)
        raise typer.Exit(1)

    external_dsn = dsn or os.environ.get("PGDORM_TEST_DSN")
    if external_dsn:
        failures = asyncio.run(_run_all(examples, external_dsn))
    else:
        with postgres_container(
            image="postgres:19-alpine",
            password="dorm",
            dbname="postgres",
            command="postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off",
        ) as pg_ctr:
            code, output = pg_ctr.exec(
                [
                    "psql",
                    "-U",
                    "postgres",
                    "-d",
                    "postgres",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    "CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS; "
                    "GRANT pg_read_all_data, pg_write_all_data TO pgdorm_rls_user; "
                    "ALTER DEFAULT PRIVILEGES FOR ROLE postgres "
                    "GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO pgdorm_rls_user;",
                ]
            )
            if code != 0:
                msg = (
                    output.decode("utf-8", errors="replace")
                    if isinstance(output, bytes)
                    else str(output)
                )
                raise RuntimeError(f"Failed to bootstrap pgdorm_rls_user: {msg}")
            base_dsn = (
                f"postgresql://postgres:dorm@"
                f"{pg_ctr.get_container_host_ip()}:{pg_ctr.get_exposed_port(5432)}/postgres"
            )
            failures = asyncio.run(_run_all(examples, base_dsn))

    if failures:
        print(
            f"FAIL: {len(failures)}/{len(examples)} examples failed on a fresh PG 19 DB:",
            file=sys.stderr,
        )
        for msg in failures:
            print(f"  - {msg}", file=sys.stderr)
        raise typer.Exit(1)

    print(
        f"OK: all {len(examples)} examples passed on a fresh PG 19 DB (first-shift.md setup only)."
    )


def main(argv: Sequence[str] | None = None) -> int:
    cmd = typer.main.get_command(_APP)
    try:
        cmd.main(
            args=list(argv) if argv is not None else None,
            prog_name=_APP.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

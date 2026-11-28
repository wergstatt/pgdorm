import subprocess
from collections.abc import Sequence

from pgdorm.testing import PgContainerInfo, TestDB


def _psql_cmd(pg_info: PgContainerInfo, *, single_tx: bool = False) -> list[str]:
    base_flags = ["-v", "ON_ERROR_STOP=1", "-X", "-q"]
    if single_tx:
        base_flags.append("--single-transaction")
    if pg_info.container_id is not None:
        return [
            "docker",
            "exec",
            "-i",
            pg_info.container_id,
            "psql",
            "-U",
            pg_info.user,
            "-d",
            pg_info.database,
            *base_flags,
        ]
    return ["psql", pg_info.dsn, *base_flags]


def load_sql_schema(pg_db: TestDB, pg_info: PgContainerInfo, sql: str) -> None:
    """Seed an isolated `pg_db.schema` with arbitrary legacy PostgreSQL DDL/SQL via `psql`."""
    script = f'SET search_path TO "{pg_db.schema}", public;\n{sql}\n'
    res = subprocess.run(
        _psql_cmd(pg_info, single_tx=False),
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"psql failed loading schema into {pg_db.schema!r} (exit {res.returncode}):\n"
            f"STDERR:\n{res.stderr}\nSTDOUT:\n{res.stdout}"
        )


def run_external_sql_tx(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    statements: Sequence[str],
) -> str:
    """Execute SQL statements inside one atomic external `psql --single-transaction` session."""
    body = ";\n".join(s.rstrip().rstrip(";") for s in statements if s.strip())
    script = f'SET search_path TO "{pg_db.schema}", public;\n{body};\n'
    res = subprocess.run(
        _psql_cmd(pg_info, single_tx=True),
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"External atomic SQL tx failed in {pg_db.schema!r} (exit {res.returncode}):\n"
            f"STDERR:\n{res.stderr}\nSTDOUT:\n{res.stdout}"
        )
    return res.stdout

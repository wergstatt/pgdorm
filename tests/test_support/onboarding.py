import io
import shutil
import subprocess
import tarfile
import uuid
from collections.abc import Sequence

import docker

from pgdorm.testing import PgContainerInfo, TestDB, find_native_pg_binaries
from tests.test_support.fixtures import get_test_db_name, worker_db_dsn


def _resolve_psql_binary(major_version: int) -> str:
    if (bins := find_native_pg_binaries(major_version)) and bins.psql is not None:
        return str(bins.psql)
    return shutil.which("psql") or "psql"


def _run_psql(
    pg_info: PgContainerInfo,
    script: str,
    *,
    single_tx: bool,
    database: str | None = None,
) -> tuple[int, str, str]:
    base_flags = ["-v", "ON_ERROR_STOP=1", "-X", "-q"]
    if single_tx:
        base_flags.append("--single-transaction")
    if pg_info.container_id is not None:
        # Use docker-py (already wired to DOCKER_HOST in DinD CI) so tests never need a docker CLI.
        client = docker.from_env()
        try:
            container = client.containers.get(pg_info.container_id)
            fname = f"pgdorm_{uuid.uuid4().hex}.sql"
            payload = script.encode("utf-8")
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tf:
                info = tarfile.TarInfo(name=fname)
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            container.put_archive("/tmp", buf.getvalue())
            remote = f"/tmp/{fname}"
            flags = " ".join(base_flags)
            cmd = [
                "sh",
                "-c",
                f'psql -U "$1" -d "$2" {flags} -f "$3"; rc=$?; rm -f "$3"; exit $rc',
                "sh",
                pg_info.user,
                database or pg_info.database,
                remote,
            ]
            result = container.exec_run(cmd, demux=True)
            out_b, err_b = result.output
            stdout = (out_b or b"").decode("utf-8", errors="replace")
            stderr = (err_b or b"").decode("utf-8", errors="replace")
            return int(result.exit_code), stdout, stderr
        finally:
            client.close()
    target_dsn = worker_db_dsn(pg_info, database) if database else pg_info.dsn
    psql_bin = _resolve_psql_binary(pg_info.major_version)
    res = subprocess.run(
        [psql_bin, target_dsn, *base_flags],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    return res.returncode, res.stdout, res.stderr


def load_sql_schema(pg_db: TestDB, pg_info: PgContainerInfo, sql: str) -> None:
    """Seed an isolated `pg_db.schema` with arbitrary legacy PostgreSQL DDL/SQL via `psql`."""
    script = f'SET search_path TO "{pg_db.schema}", public;\n{sql}\n'
    rc, stdout, stderr = _run_psql(
        pg_info, script, single_tx=False, database=get_test_db_name(pg_db)
    )
    if rc != 0:
        raise RuntimeError(
            f"psql failed loading schema into {pg_db.schema!r} (exit {rc}):\n"
            f"STDERR:\n{stderr}\nSTDOUT:\n{stdout}"
        )


def run_external_sql_tx(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    statements: Sequence[str],
) -> str:
    """Execute SQL statements inside one atomic external `psql --single-transaction` session."""
    body = ";\n".join(s.rstrip().rstrip(";") for s in statements if s.strip())
    script = f'SET search_path TO "{pg_db.schema}", public;\n{body};\n'
    rc, stdout, stderr = _run_psql(
        pg_info, script, single_tx=True, database=get_test_db_name(pg_db)
    )
    if rc != 0:
        raise RuntimeError(
            f"External atomic SQL tx failed in {pg_db.schema!r} (exit {rc}):\n"
            f"STDERR:\n{stderr}\nSTDOUT:\n{stdout}"
        )
    return stdout

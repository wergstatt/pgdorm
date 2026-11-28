"""Fresh-database onboarding verifier: proves every example works following `first-shift.md` only.

Spins up a plain `postgres:18-alpine` container, applies ONLY the two SQL commands documented in
`docs/guide/first-shift.md` (`CREATE EXTENSION IF NOT EXISTS btree_gist;` and
`CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;`), and executes every `examples/<NNN>_*.py`
script as a standalone subprocess.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

from testcontainers.community.postgres import PostgresContainer

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
_EXAMPLE_RE = re.compile(r"^\d{3}_[a-z][a-z0-9_]*\.py$")


def discover_examples() -> list[Path]:
    return sorted(p for p in EXAMPLES_DIR.glob("*.py") if _EXAMPLE_RE.match(p.name))


def main() -> int:
    examples = discover_examples()
    if not examples:
        print("FAIL: no example scripts found in examples/", file=sys.stderr)
        return 1

    with PostgresContainer(
        image="postgres:18-alpine",
        username="postgres",
        password="dorm",
        dbname="postgres",
        driver=None,
    ) as pg_ctr:
        container_id = pg_ctr.get_wrapped_container().id
        # Apply ONLY the exact setup commands documented in docs/guide/first-shift.md.
        setup_cmd = [
            "docker",
            "exec",
            "-i",
            str(container_id),
            "psql",
            "-U",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "CREATE EXTENSION IF NOT EXISTS btree_gist;",
            "-c",
            "CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;",
        ]
        subprocess.run(setup_cmd, check=True, stdout=subprocess.DEVNULL)

        dsn = (
            f"postgresql://postgres:dorm@"
            f"{pg_ctr.get_container_host_ip()}:{pg_ctr.get_exposed_port(5432)}/postgres"
        )
        env = os.environ.copy()
        env["DATABASE_URL"] = dsn

        failures: list[str] = []
        for path in examples:
            res = subprocess.run(
                [sys.executable, str(path)],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                tail = (res.stderr or res.stdout).strip().splitlines()[-4:]
                failures.append(f"{path.name}: exit {res.returncode} — {' | '.join(tail)}")

    if failures:
        print(
            f"FAIL: {len(failures)}/{len(examples)} examples failed on a fresh PG 18 DB:",
            file=sys.stderr,
        )
        for msg in failures:
            print(f"  - {msg}", file=sys.stderr)
        return 1

    print(
        f"OK: all {len(examples)} examples passed on a fresh PG 18 DB (first-shift.md setup only)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

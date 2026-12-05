"""Fresh-database onboarding verifier: proves every example works following `first-shift.md` only.

Spins up a plain `postgres:18-alpine` container, applies ONLY the SQL documented in
`docs/guide/first-shift.md` (`CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;`; pgdorm installs
extensions such as `btree_gist` itself), and executes every `examples/<NNN>_*.py` script as a
standalone subprocess (bootstrapping `_pgdorm` / `btree_gist` via the first migration example, then
fanning out the remaining schema-isolated examples concurrently).
"""

import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pgdorm.testing import postgres_container

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
_EXAMPLE_RE = re.compile(r"^\d{3}_[a-z][a-z0-9_]*\.py$")


def discover_examples() -> list[Path]:
    return sorted(p for p in EXAMPLES_DIR.glob("*.py") if _EXAMPLE_RE.match(p.name))


def _run_example(path: Path, container_id: str, base_dsn: str) -> str | None:
    db_name = f"ex_{path.stem}"
    subprocess.run(
        [
            "docker",
            "exec",
            container_id,
            "psql",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f'CREATE DATABASE "{db_name}";',
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    env = os.environ.copy()
    env["DATABASE_URL"] = f"{base_dsn}/{db_name}"
    res = subprocess.run(
        [sys.executable, str(path)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [
            "docker",
            "exec",
            container_id,
            "psql",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE);',
        ],
        check=False,
        stdout=subprocess.DEVNULL,
    )
    if res.returncode == 0:
        return None
    tail = (res.stderr or res.stdout).strip().splitlines()[-4:]
    return f"{path.name}: exit {res.returncode} — {' | '.join(tail)}"


def _split_bootstrap(examples: list[Path]) -> tuple[Path, list[Path]]:
    # Run the first migration example alone so database-wide `_pgdorm` ledger + `btree_gist`
    # extension creation happens once without concurrent DDL races on an empty database.
    boot = next((p for p in examples if "mig_internship" in p.name), examples[0])
    rest = [p for p in examples if p != boot]
    return boot, rest


def main() -> int:
    examples = discover_examples()
    if not examples:
        print("FAIL: no example scripts found in examples/", file=sys.stderr)
        return 1

    with postgres_container(password="dorm", dbname="postgres") as pg_ctr:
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
            "CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;",
        ]
        subprocess.run(setup_cmd, check=True, stdout=subprocess.DEVNULL)

        base_dsn = (
            f"postgresql://postgres:dorm@"
            f"{pg_ctr.get_container_host_ip()}:{pg_ctr.get_exposed_port(5432)}"
        )

        boot, rest = _split_bootstrap(examples)
        failures: list[str] = []
        if err := _run_example(boot, str(container_id), base_dsn):
            failures.append(err)

        workers = max(1, min(8, os.cpu_count() or 4, len(rest) or 1))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for err in pool.map(lambda p: _run_example(p, str(container_id), base_dsn), rest):
                if err is not None:
                    failures.append(err)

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

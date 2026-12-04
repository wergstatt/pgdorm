"""Shared machinery for `tests/cases/`: load upstream SQL, run adoption-ladder rungs, capture.

A rung's outcome is data, not a pass/fail: it is captured under `__captured__/ladder/`, and the
test fails when the live outcome differs from the capture. Fixing pgdorm (or breaking it) shows
up as a changed capture that has to be acknowledged with `--update-examples`.
"""

import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema, run_external_sql_tx


def prepare_schema(pg_db: TestDB, pg_info: PgContainerInfo, schema: str) -> None:
    if schema != pg_db.schema:
        run_external_sql_tx(pg_db, pg_info, [f'CREATE SCHEMA "{schema}"'])


def apply_sql(pg_db: TestDB, pg_info: PgContainerInfo, schema: str, sql: str) -> None:
    """Run upstream SQL against `schema` in one transaction, as a migration would.

    `CREATE INDEX CONCURRENTLY` cannot run in a transaction; such migrations run statement by
    statement, as their projects instruct.
    """
    if "concurrently" in sql.lower():
        load_sql_schema(pg_db, pg_info, f'SET search_path TO "{schema}", public;\n{sql}')
        return
    run_external_sql_tx(pg_db, pg_info, [f'SET LOCAL search_path TO "{schema}", public', sql])


def drop_schema(pg_db: TestDB, pg_info: PgContainerInfo, schema: str) -> None:
    if schema != pg_db.schema:
        run_external_sql_tx(pg_db, pg_info, [f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'])


def record(
    folder: Path, name: str, outcome: Mapping[str, object], request: pytest.FixtureRequest
) -> None:
    update = bool(request.config.getoption("--update-examples"))
    ladder_path = folder.parent / "ladder.json"
    data: dict[str, object] = (
        json.loads(ladder_path.read_text(encoding="utf-8")) if ladder_path.is_file() else {}
    )
    if update:
        data[name] = dict(outcome)
        ladder_path.parent.mkdir(parents=True, exist_ok=True)
        ladder_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return
    expected = json.dumps(data.get(name), indent=2, sort_keys=True) + "\n"
    actual = json.dumps(dict(outcome), indent=2, sort_keys=True) + "\n"
    if expected != actual:
        raise AssertionError(
            f"Ladder capture mismatch for {name!r} in {ladder_path}.\n"
            f"Run with --update-examples to accept.\nExpected:\n{expected}\nActual:\n{actual}"
        )


def neutral(text: str, *schemas: str) -> str:
    """Strip per-test schema names so outcomes are stable across runs."""
    for i, schema in enumerate(sorted(schemas, key=len, reverse=True)):
        text = text.replace(schema, f"<schema{i}>" if len(schemas) > 1 else "public")
    return text


def error_text(exc: BaseException, *schemas: str) -> str:
    first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return neutral(f"{type(exc).__name__}: {first}", *schemas)


@asynccontextmanager
async def schema_pool(info: PgContainerInfo, schema: str) -> AsyncGenerator[pg.Pool]:
    pool = await pg.Pool.connect(info.dsn, search_path=schema, max_size=2)
    try:
        yield pool
    finally:
        await pool.close()


async def bind_models(pool: pg.Pool, schema: str) -> tuple[str, pgm.MigrationApp]:
    code = (await pgm.scaffold_from_db(pool, schema=schema)).code
    ns: dict[str, object] = {}
    exec(compile(code, "<scaffold>", "exec"), ns)
    app = ns["APP"]
    assert isinstance(app, pgm.MigrationApp)
    return code, app


async def converge(pool: pg.Pool, schema: str, app: pgm.MigrationApp) -> int:
    """Plan `schema` towards `app`, apply every step, return the number of planned ops."""
    plan = await pgm.plan_migration(
        pool, app.tables, schema=schema, online=False, ignore_tables=app.ignore_tables
    )
    for step in plan.steps:
        await pgm.execute_step(pool, step)
    return len(plan.ops)


async def residual(pool: pg.Pool, schema: str, app: pgm.MigrationApp) -> int:
    plan = await pgm.plan_migration(
        pool, app.tables, schema=schema, ignore_tables=app.ignore_tables
    )
    return len(plan.ops)


async def run_audit(pool: pg.Pool, schema: str) -> dict[str, object]:
    report = (await pgm.audit_schema(pool, schema=schema)).to_dict()
    unmanaged = report["unmanaged_objects"]
    assert isinstance(unmanaged, dict)
    return {
        "status": "pass" if report["migratable"] else "fail",
        "tables": report["table_count"],
        "counts": report["counts"],
        "unmanaged": {k: len(v) if isinstance(v, list) else 0 for k, v in unmanaged.items()},
    }


async def run_bind(pool: pg.Pool, schema: str) -> dict[str, object]:
    try:
        scaf = await pgm.scaffold_from_db(pool, schema=schema)
        ns: dict[str, object] = {}
        exec(compile(scaf.code, "<scaffold>", "exec"), ns)
        app = ns["APP"]
        assert isinstance(app, pgm.MigrationApp)
        pg.Registry(*app.tables).freeze()
        adopted = await pgm.plan_adoption(
            pool, app.tables, adoption=scaf.adoption_map, schema=schema
        )
    except Exception as exc:
        return {"status": "fail", "detail": error_text(exc, schema)}
    return {"status": "pass", "adoption_ops": len(adopted.plan.ops)}


async def run_fresh_build(
    pg_info: PgContainerInfo, src_schema: str, dst_schema: str
) -> dict[str, object]:
    try:
        async with schema_pool(pg_info, src_schema) as src_pool:
            _code, app = await bind_models(src_pool, src_schema)
        async with schema_pool(pg_info, dst_schema) as dst_pool:
            planned = await converge(dst_pool, dst_schema, app)
            left = await residual(dst_pool, dst_schema, app)
    except Exception as exc:
        return {"status": "fail", "detail": error_text(exc, src_schema, dst_schema)}
    if left == 0:
        return {"status": "pass", "planned_ops": planned}
    return {"status": "fail", "detail": f"{left} residual ops after fresh build"}

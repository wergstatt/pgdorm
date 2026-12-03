import ast
import json
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema, run_external_sql_tx

CORPORA_DIR = Path(__file__).parent


def _discover_corpora() -> list[tuple[str, Path]]:
    return [
        (d.name, d)
        for d in sorted(CORPORA_DIR.iterdir())
        if d.is_dir() and (d / "schema.sql").is_file() and (d / "case.toml").is_file()
    ]


ALL_CORPORA = _discover_corpora()


def _exec_models(code: str) -> tuple[pgm.MigrationApp, pgm.AdoptionMap, dict[str, object]]:
    ast.parse(code)
    ns: dict[str, object] = {}
    exec(compile(code, "<corpus-scaffold>", "exec"), ns)
    app = ns["APP"]
    adoption = ns["ADOPTION_MAP"]
    assert isinstance(app, pgm.MigrationApp)
    assert isinstance(adoption, pgm.AdoptionMap)
    pg.Registry(*app.tables).freeze()
    return app, adoption, ns


def _normalize_schema(text: str, schema: str) -> str:
    return text.replace(schema, "public")


def _normalize_obj(obj: Any, schema: str) -> Any:
    if isinstance(obj, str):
        return _normalize_schema(obj, schema)
    if isinstance(obj, list):
        return [_normalize_obj(v, schema) for v in obj]
    if isinstance(obj, dict):
        return {k: _normalize_obj(v, schema) for k, v in obj.items()}
    return obj


def _assert_or_update(path: Path, content: str, *, update: bool) -> None:
    expected = content.rstrip() + "\n"
    if update:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(expected, encoding="utf-8")
        return
    if not path.is_file():
        raise AssertionError(f"Missing corpus capture {path}. Re-run with --update-onboarding.")
    assert path.read_text(encoding="utf-8") == expected


@pytest.mark.integration
@pytest.mark.parametrize(
    ("corpus_id", "corpus_dir"),
    ALL_CORPORA,
    ids=[cid for cid, _ in ALL_CORPORA],
)
async def test_benchmark_corpus_bind_ladder(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
    corpus_id: str,
    corpus_dir: Path,
) -> None:
    """Real-world benchmark corpus gate: audit -> bind scaffold -> 0-op plan -> typed queries."""
    update = bool(request.config.getoption("--update-onboarding"))
    captured = corpus_dir / "__captured__"
    cfg = tomllib.loads((corpus_dir / "case.toml").read_text(encoding="utf-8"))
    load_sql_schema(pg_db, pg_info, (corpus_dir / "schema.sql").read_text(encoding="utf-8"))

    # Rung 1: audit-schema never crashes (including aggregates, partitions, cycles, domains).
    report = await pgm.audit_schema(pg_db, schema=pg_db.schema)
    assert report.migratable is bool(cfg["expect_migratable"])
    _assert_or_update(
        captured / "audit.json",
        json.dumps(_normalize_obj(report.to_dict(), pg_db.schema), indent=2, sort_keys=True),
        update=update,
    )

    # Rung 2: scaffold --mode bind imports cleanly and passes Registry.freeze().
    scaf = await pgm.scaffold_from_db(pg_db, schema=pg_db.schema, mode=pgm.enums.ScaffoldMode.BIND)
    assert set(scaf.table_names) == set(cfg["expect_tables"])
    app, _adoption, ns = _exec_models(scaf.code)
    _assert_or_update(
        captured / "bind_models.py.txt",
        _normalize_schema(scaf.code, pg_db.schema),
        update=update,
    )

    # Rung 3: strict zero-DDL idempotence (plan_migration == 0 ops, zero FKs dropped).
    plan = await pgm.plan_migration(pg_db, app.tables, schema=pg_db.schema)
    assert plan.ops == (), f"{corpus_id}: bind mode must produce 0 ops, got: {plan.ops}"

    # Rung 4: baseline + typed pgdorm ORM queries execute cleanly against untouched tables.
    await pgm.baseline_schema(pg_db, app.tables, schema=pg_db.schema)
    drift = await pgm.check_drift(pg_db, schema=pg_db.schema, tables=app.tables)
    assert drift.in_sync, f"{corpus_id}: bind baseline drift: {drift.items}"

    for tbl_cls in app.tables:
        rows = await pg_db.all(pg.select(tbl_cls).limit(5))
        assert isinstance(rows, list)

    # Corpus-specific contract proofs.
    if corpus_id == "01_pgbench":
        branches = ns["PgbenchBranches"]
        tellers = ns["PgbenchTellers"]
        accounts = ns["PgbenchAccounts"]
        history = ns["PgbenchHistory"]
        assert isinstance(branches, type)
        assert issubclass(branches, pg.Table)
        assert isinstance(tellers, type)
        assert issubclass(tellers, pg.Table)
        assert isinstance(accounts, type)
        assert issubclass(accounts, pg.Table)
        assert isinstance(history, type)
        assert issubclass(history, pg.Table)

        # Seed 1 branch, 1 teller, 1 account via typed ORM, then run a 1-RTT TPC-B-like tx.
        await pg_db.execute(pg.insert(branches).values(branches(bid=1, bbalance=0, filler="b")))
        await pg_db.execute(
            pg.insert(tellers).values(tellers(tid=1, bid=1, tbalance=0, filler="t"))
        )
        await pg_db.execute(
            pg.insert(accounts).values(accounts(aid=1, bid=1, abalance=100, filler="a"))
        )
        abal_c = cast(pg.Col[int], accounts.__pg_columns__["abalance"])
        aid_c = cast(pg.Col[int], accounts.__pg_columns__["aid"])
        tbal_c = cast(pg.Col[int], tellers.__pg_columns__["tbalance"])
        tid_c = cast(pg.Col[int], tellers.__pg_columns__["tid"])
        bbal_c = cast(pg.Col[int], branches.__pg_columns__["bbalance"])
        bid_c = cast(pg.Col[int], branches.__pg_columns__["bid"])
        async with (
            pg_db.trace() as tr,
            pg_db.transaction() as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            pipe.add(pg.update(accounts).set(abalance=abal_c + 50).where(aid_c == 1))
            pipe.add(pg.update(tellers).set(tbalance=tbal_c + 50).where(tid_c == 1))
            pipe.add(pg.update(branches).set(bbalance=bbal_c + 50).where(bid_c == 1))
            pipe.add(
                pg.insert(history).values(
                    history(tid=1, bid=1, aid=1, delta=50, mtime=None, filler="ok")
                )
            )
        assert tr.rtts == 1
        # Verify legacy pgbench-style SQL consumer still sees untouched table/column names.
        out = run_external_sql_tx(
            pg_db,
            pg_info,
            ["SELECT abalance FROM pgbench_accounts WHERE aid = 1"],
        )
        assert "150" in out


@pytest.mark.integration
async def test_pgbench_partitioned_bind_and_assimilate(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """V11: partitioned pgbench must lint cleanly in both bind and assimilate modes."""
    load_sql_schema(
        pg_db,
        pg_info,
        """
        CREATE TABLE pgbench_branches (bid int PRIMARY KEY, bbalance int, filler char(88));
        CREATE TABLE pgbench_tellers (tid int PRIMARY KEY, bid int, tbalance int, filler char(84));
        CREATE TABLE pgbench_accounts (
            aid int NOT NULL,
            bid int,
            abalance int,
            filler char(84),
            PRIMARY KEY (aid)
        ) PARTITION BY HASH (aid);
        CREATE TABLE pgbench_accounts_1 PARTITION OF pgbench_accounts
            FOR VALUES WITH (MODULUS 2, REMAINDER 0);
        CREATE TABLE pgbench_accounts_2 PARTITION OF pgbench_accounts
            FOR VALUES WITH (MODULUS 2, REMAINDER 1);
        """,
    )
    scaf_bind = await pgm.scaffold_from_db(
        pg_db, schema=pg_db.schema, mode=pgm.enums.ScaffoldMode.BIND
    )
    app_bind, _, _ = _exec_models(scaf_bind.code)
    plan_bind = await pgm.plan_migration(pg_db, app_bind.tables, schema=pg_db.schema)
    assert plan_bind.ops == ()

    scaf_assim = await pgm.scaffold_from_db(
        pg_db, schema=pg_db.schema, mode=pgm.enums.ScaffoldMode.ASSIMILATE
    )
    _exec_models(scaf_assim.code)


@pytest.mark.integration
async def test_tpcc_derived_composite_pk_order_and_atomic_assimilate(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """V3, V4, V5: TPC-C composite PK order is preserved, no false unindexed FKs, atomic adopt."""
    sql = (CORPORA_DIR / "02_tpcc_derived" / "schema.sql").read_text(encoding="utf-8")
    load_sql_schema(pg_db, pg_info, sql)

    live = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert live.tables["customer"].pk_columns() == ("c_w_id", "c_d_id", "c_id")
    assert live.tables["order_line"].pk_columns() == ("ol_w_id", "ol_d_id", "ol_o_id", "ol_number")

    # Audit must NOT emit false UNINDEXED_FK findings for FKs covered by composite PK prefixes.
    report = await pgm.audit_schema(pg_db, schema=pg_db.schema)
    unindexed_msgs = [f.message for f in report.findings if f.code == "UNINDEXED_FK"]
    for covered_fk in (
        "district_d_w_id_fkey",
        "customer_c_w_id_c_d_id_fkey",
        "new_order_no_w_id_no_d_id_no_o_id_fkey",
        "stock_s_w_id_fkey",
        "order_line_ol_w_id_ol_d_id_ol_o_id_fkey",
    ):
        assert not any(covered_fk in msg for msg in unindexed_msgs), (
            f"False positive UNINDEXED_FK for PK-covered {covered_fk}: {unindexed_msgs}"
        )

    # Full assimilation (PK swaps with dependent FKs!) must succeed atomically with 0 replan ops.
    scaf = await pgm.scaffold_from_db(
        pg_db, schema=pg_db.schema, mode=pgm.enums.ScaffoldMode.ASSIMILATE
    )
    app, adoption, _ = _exec_models(scaf.code)
    ap = await pgm.plan_adoption(
        pg_db,
        app.tables,
        adoption=adoption,
        schema=pg_db.schema,
        version="0001_tpcc_adopt",
        name="tpcc_adopt",
        online=True,
    )
    mig = pgm.Migration(version="0001_tpcc_adopt", name="tpcc_adopt", ops=ap.plan.ops)
    await pgm.upgrade_schema(
        pg_db,
        (mig,),
        schema=pg_db.schema,
        tables=app.tables,
        online=True,
        allow_breaking=True,
        allow_destructive=True,
    )
    replan = await pgm.plan_migration(pg_db, app.tables, schema=pg_db.schema)
    assert replan.ops == (), f"TPC-C post-assimilation re-plan not empty: {replan.ops}"

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.readonly.schema import LedgerItem

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


async def test_readonly_pool_and_transaction_capabilities(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(LedgerItem)
    await pg_db.execute(
        pg.insert_many(
            LedgerItem,
            [
                LedgerItem(label="alpha", amount=100),
                LedgerItem(label="beta", amount=250),
            ],
        )
    )

    ro = pg_db.read_only()
    assert isinstance(ro, pg.ReadPool)
    assert not isinstance(ro, pg.Pool)
    assert isinstance(pg_db, pg.ReadPool)

    # ReadPool fuses `BEGIN READ ONLY` + query + `COMMIT` in 1 single RTT.
    stmt = pg.select(LedgerItem).order_by(LedgerItem.ledger_item_id.asc()).tag("ro.list")
    async with ro.trace() as tr:
        rows = await ro.all(stmt)
    assert [r.label for r in rows] == ["alpha", "beta"]
    assert tr.rtts == 1

    # ReadPool supports json(), json_one(), arrow(), one_or_none(), explain(), and non-closing exit.
    raw_json = await ro.json(stmt)
    assert len(json.loads(raw_json)) == 2
    one_stmt = pg.select(LedgerItem).where(LedgerItem.label == "alpha").tag("ro.one")
    raw_one = await ro.json_one(one_stmt)
    assert json.loads(raw_one)["label"] == "alpha"
    arrow_stream = await ro.arrow(stmt)
    assert hasattr(arrow_stream, "__arrow_c_stream__")
    assert await ro.one_or_none(pg.select(LedgerItem).where(LedgerItem.label == "missing")) is None
    assert (await ro.one_or_none(one_stmt)) is not None
    with pytest.raises(LookupError, match="at most 1"):
        await ro.one_or_none(stmt)
    with pytest.raises(LookupError, match="exactly 1"):
        await ro.one(stmt)
    plan = await ro.explain(stmt, disable_seqscan=False)
    async with ro:
        first = await ro.one(one_stmt)
        assert first.amount == 100
    # Exiting a borrowed ReadPool view must NOT close the parent Pool.
    assert len(await pg_db.all(stmt)) == 2

    # Standalone ReadPool.connect() owns and closes its own connection pool.
    async with await pg.ReadPool.connect(
        pg_info.dsn,
        max_size=2,
        search_path=pg_db.schema,
        pool_mode=pg_info.pool_mode,
    ) as standalone_ro:
        assert len(await standalone_ro.all(stmt)) == 2

    # `pool.transaction(read_only=True)` and `pool.read_transaction()` yield ReadTransaction.
    async with pg_db.transaction(read_only=True) as rtx:
        assert isinstance(rtx, pg.ReadTransaction)
        assert not isinstance(rtx, pg.Transaction)
        fetched = await rtx.all(stmt)
        assert len(fetched) == 2
        assert json.loads(await rtx.json_one(one_stmt))["amount"] == 100
        assert hasattr(await rtx.arrow(stmt), "__arrow_c_stream__")
        assert (await rtx.one_or_none(one_stmt)) is not None
        with pytest.raises(LookupError, match="at most 1"):
            await rtx.one_or_none(stmt)
        with pytest.raises(LookupError, match="exactly 1"):
            await rtx.one(stmt)

    # ReadTransaction rolls back cleanly if caller raises inside `read_transaction()`
    with pytest.raises(RuntimeError, match="ro-abort"):
        async with ro.read_transaction() as rtx_abort:
            await rtx_abort.all(stmt)
            raise RuntimeError("ro-abort")

    sneaky_delete: Any = pg.delete(LedgerItem).where(LedgerItem.ledger_item_id == 1)
    async with ro.read_transaction() as rtx2:
        assert isinstance(rtx2, pg.ReadTransaction)
        # Even if an untyped caller bypasses `ty`, PostgreSQL rejects mutations (`25006`).
        with pytest.raises(pg.PostgresError) as exc_info:
            await rtx2.all(sneaky_delete)
        assert exc_info.value.sqlstate == "25006"

    # Runtime check on ReadPool single-shot call: fused `BEGIN READ ONLY` rejects DML (`25006`).
    with pytest.raises(pg.PostgresError) as exc_info2:
        await ro.all(sneaky_delete)
    assert exc_info2.value.sqlstate == "25006"

    # Write Transaction exposes typed DML with normal rollback/commit semantics.
    with pytest.raises(RuntimeError):
        async with pg_db.transaction() as tx:
            assert isinstance(tx, pg.Transaction)
            assert isinstance(tx, pg.ReadTransaction)
            await tx.execute(
                pg.insert(LedgerItem).values(LedgerItem(label="rolled_back", amount=999))
            )
            raise RuntimeError("abort")
    assert len(await ro.all(stmt)) == 2

    async with pg_db.transaction() as tx:
        await tx.execute(pg.insert(LedgerItem).values(LedgerItem(label="committed", amount=42)))
    assert len(await ro.all(stmt)) == 3

    readme, svg = render_scenario_readme(
        title="Read-Only Pool & Transaction Capabilities",
        overview=(
            "Static `ty` + runtime PostgreSQL `BEGIN READ ONLY` capability separation via "
            "`pg.ReadPool` and `pg.ReadTransaction`."
        ),
        tables=[LedgerItem],
        records=[
            SpecRecord(
                test_name="1-RTT ReadPool Query",
                sql=ro.compile(stmt).sql,
                rtts=tr.rtts,
                plan_summary=plan.summary(),
            )
        ],
        test_file="test_readonly.py",
    )
    write_or_check_readme(
        Path(__file__).with_name("README.md"),
        readme,
        svg_content=svg,
        update=bool(request.config.getoption("--update-readmes")),
        check=bool(request.config.getoption("--check-readmes")),
    )


def test_readonly_capabilities_rejected_statically_by_ty(tmp_path: Path) -> None:
    """Verify `ty` statically rejects DML mutations on `ReadPool` and `ReadTransaction`."""
    bad_file = tmp_path / "bad_readonly.py"
    bad_file.write_text(
        "\n".join(
            [
                "import pgdorm as pg",
                "from tests.readonly.schema import LedgerItem",
                "",
                "async def bad(ro: pg.ReadPool, pool: pg.Pool) -> None:",
                "    await ro.execute(pg.delete(LedgerItem).where(LedgerItem.ledger_item_id == 1))",
                "    await ro.all(pg.insert(LedgerItem).values(LedgerItem(label='x')))",
                "    pq_del = pg.prepare(",
                "        lambda lid: pg.delete(LedgerItem).where(LedgerItem.ledger_item_id == lid)",
                "    )",
                "    await ro.all(pq_del.bind(1))",
                "    await ro.execute_raw('DROP TABLE ledger_item')",
                "    async with pool.transaction(read_only=True) as rtx:",
                "        del_q = pg.delete(LedgerItem).where(LedgerItem.ledger_item_id == 1)",
                "        upd_q = pg.update(LedgerItem).set(LedgerItem.amount, 1)",
                "        await rtx.all(del_q)",
                "        await rtx.execute(upd_q.where(LedgerItem.ledger_item_id == 1))",
            ]
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ty",
            "check",
            "--extra-search-path",
            str(_REPO_ROOT / "python"),
            "--extra-search-path",
            str(_REPO_ROOT),
            str(bad_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0, (
        f"Expected `ty` to reject writes on ReadPool/ReadTransaction:\n{proc.stdout}\n{proc.stderr}"
    )
    combined = proc.stdout + proc.stderr
    assert "missing-attribute" in combined
    assert "invalid-argument-type" in combined
    assert "Object of type `ReadPool` has no attribute `execute`" in combined
    assert "Object of type `ReadTransaction` has no attribute `execute`" in combined
    assert "BoundQuery[LedgerItem]" in combined
